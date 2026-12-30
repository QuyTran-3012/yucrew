import json
import subprocess
from pathlib import Path

import pytest
from pydantic import ValidationError

from aegisflow.library.loader import LibraryError, parse, read_library
from tests.api import conftest as api_fixtures

database_url = api_fixtures.database_url
engine = api_fixtures.engine

ROOT = Path(__file__).resolve().parents[3]


def test_real_digest_and_parse():
    snapshot = read_library(ROOT / "library")
    result = subprocess.run(
        ["node", "tools/library/validate.mjs", "library", "--json"],
        cwd=ROOT,
        capture_output=True,
        check=True,
        text=True,
    )
    assert snapshot.digest == json.loads(result.stdout)["digest"]
    content = parse(snapshot.files, snapshot.digest)
    assert content.stacks
    import re

    rules = sum(
        len(re.findall(r"^```json library-rule$", text, re.M))
        for path, text in snapshot.files.items()
        if path.endswith("rules.md")
    )
    checks = sum(
        len(json.loads(text)) for path, text in snapshot.files.items() if path.endswith("/checks.json")
    )
    cases = sum(bool(re.fullmatch(r"stacks/[^/]+/cases/[0-9]{2}\.json", path)) for path in snapshot.files)
    assert sum(len(s.rules) for s in content.stacks) + len(content.foundation_rules) == rules
    assert sum(len(s.checks) for s in content.stacks) == checks
    assert sum(len(s.cases) for s in content.stacks) == cases
    with pytest.raises(ValidationError):
        content.stacks = ()


def test_symlink_rejected(tmp_path):
    # Cả trong thư mục receipt, nơi file không được tính vào digest.
    (tmp_path / "receipts").mkdir()
    for link in (tmp_path / "link", tmp_path / "receipts/link"):
        link.symlink_to(tmp_path / "missing")
        with pytest.raises(LibraryError) as exc:
            read_library(tmp_path)
        assert exc.value.code == "symlink" and exc.value.path == link.relative_to(tmp_path).as_posix()
        link.unlink()


def test_digest_utf8_order_and_exclusions(tmp_path):
    (tmp_path / "\ue000").write_text("", encoding="utf-8")
    (tmp_path / "\U00010000").write_text("x", encoding="utf-8")
    (tmp_path / "nested" / "receipts").mkdir(parents=True)
    receipt = tmp_path / "nested" / "receipts" / "x"
    receipt.write_text("a", encoding="utf-8")
    first = read_library(tmp_path)
    result = subprocess.run(
        ["node", "tools/library/validate.mjs", str(tmp_path), "--json"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert first.digest == json.loads(result.stdout)["digest"]
    receipt.write_text("b", encoding="utf-8")
    assert read_library(tmp_path).digest == first.digest
    (tmp_path / "\U00010000").write_text("y", encoding="utf-8")
    assert read_library(tmp_path).digest != first.digest


def test_digest_mismatch():
    snapshot = read_library(ROOT / "library")
    files = dict(snapshot.files)
    files["foundation/rules.md"] += "x"
    with pytest.raises(LibraryError) as exc:
        parse(files, snapshot.digest)
    assert exc.value.code == "digest_mismatch"


def test_read_rejects_cr_and_invalid_utf8(tmp_path):
    path = tmp_path / "file"
    path.write_bytes(b"\r")
    with pytest.raises(LibraryError) as exc:
        read_library(tmp_path)
    assert exc.value.code == "cr_bytes"
    path.write_bytes(bytes([255]))
    with pytest.raises(LibraryError) as exc:
        read_library(tmp_path)
    assert exc.value.code == "invalid_utf8"


def real_files():
    snapshot = read_library(ROOT / "library")
    return dict(snapshot.files), snapshot.digest


def test_cycle_rejected():
    from aegisflow.library.loader import _digest

    files, _ = real_files()
    path = "stacks/typescript/stack.yaml"
    manifest = json.loads(files[path])
    manifest["requires"] = ["react"]
    files[path] = json.dumps(manifest)
    with pytest.raises(LibraryError) as exc:
        parse(files, _digest(files))
    assert exc.value.code == "requires"


def test_case_test_changes_item_digest():
    from aegisflow.library.loader import _digest

    files, digest = real_files()
    before = parse(files, digest)
    path = "stacks/nodejs/cases/01.test.mjs"
    files[path] += "\n"
    after = parse(files, _digest(files))
    first = next(s for s in before.stacks if s.metadata.id == "nodejs")
    second = next(s for s in after.stacks if s.metadata.id == "nodejs")
    assert first.cases[0].digest != second.cases[0].digest


def test_load_two_threads_shares_one_object(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from types import SimpleNamespace

    import aegisflow.library.loader as loader

    files, digest = real_files()
    row = SimpleNamespace(digest=digest, content={"files": files})
    original = loader.parse
    calls = []

    def counted(files, digest):
        calls.append(1)
        return original(files, digest)

    loader.clear_cache()
    monkeypatch.setattr(loader, "parse", counted)
    barrier = Barrier(2, timeout=10)

    def run():
        barrier.wait()
        return loader.load(row, digest)

    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(run)
        b = pool.submit(run)
        assert a.result(timeout=20) is b.result(timeout=20)
    assert len(calls) == 1
    loader.clear_cache()
    assert loader.load(row, digest) == a.result()


def test_stored_release_survives_disk_removal(tmp_path, engine):
    import shutil

    from sqlalchemy import text

    from aegisflow.library.loader import _digest, clear_cache, load

    files, digest = real_files()
    folder = tmp_path / "library"
    shutil.copytree(ROOT / "library", folder)
    with engine.connect() as conn:
        transaction = conn.begin()
        try:
            conn.execute(text("INSERT INTO actor (id,kind,name) VALUES ('c03-test','owner','Test')"))
            conn.execute(
                text(
                    "INSERT INTO library_release (digest,version,content,state,revision,created_by) "
                    "VALUES (:digest, :version, CAST(:content AS jsonb), 'draft', 1, 'c03-test')"
                ),
                {"digest": digest, "version": "c03-" + digest, "content": json.dumps({"files": files})},
            )
            clear_cache()
            first = load(conn, digest)
            shutil.rmtree(folder)
            clear_cache()
            assert _digest(files) == digest
            assert load(conn, digest) == first
        finally:
            transaction.rollback()


def test_unknown_file_and_missing_manifest_path():
    from aegisflow.library.loader import _digest

    files, _ = real_files()
    files["stacks/nodejs/unlisted.txt"] = "data"
    with pytest.raises(LibraryError) as exc:
        parse(files, _digest(files))
    assert exc.value.code == "unknown_file"
    del files["stacks/nodejs/unlisted.txt"]
    del files["stacks/nodejs/review.md"]
    with pytest.raises(LibraryError) as exc:
        parse(files, _digest(files))
    assert exc.value.code == "path_missing"


def test_load_distinguishes_missing_corrupt_invalid():
    from types import SimpleNamespace

    from aegisflow.library.loader import _digest, load

    with pytest.raises(LibraryError) as exc:
        load(None, "a" * 64)
    assert exc.value.code == "missing"
    files, digest = real_files()
    row = SimpleNamespace(digest=digest, content={"files": {**files, "format.json": "changed"}})
    with pytest.raises(LibraryError) as exc:
        load(row, digest)
    assert exc.value.code == "digest_mismatch"
    files["format.json"] = "{"
    digest = _digest(files)
    row = SimpleNamespace(digest=digest, content={"files": files})
    with pytest.raises(LibraryError) as exc:
        load(row, digest)
    assert exc.value.code == "invalid"


def test_file_limit_and_parent_symlink(tmp_path):
    path = tmp_path / "file"
    path.write_bytes(b"x" * (1048576 + 1))
    with pytest.raises(LibraryError) as exc:
        read_library(tmp_path)
    assert exc.value.code == "limit"
    path.unlink()
    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "link"
    link.symlink_to(target, target_is_directory=True)
    with pytest.raises(LibraryError) as exc:
        read_library(link)
    assert exc.value.code == "read_error"


def test_check_without_rule_takes_every_source_of_its_stack():
    from aegisflow.library.loader import _digest, references

    files, digest = real_files()
    content = parse(files, digest)
    refs = {ref.id: ref for ref in references(content)}
    stack = next(s for s in content.stacks if s.metadata.id == "nodejs")
    bare = [c.id for c in stack.checks if not json.loads(c.content)["rule_ids"]]
    assert bare
    for id in bare:
        assert refs[id].source_digests == tuple(sorted(set(stack.metadata.source_digests.values())))
    path = "stacks/nodejs/stack.yaml"
    files[path] = json.dumps({**json.loads(files[path]), "source_digests": {}})
    with pytest.raises(LibraryError) as exc:
        references(parse(files, _digest(files)))
    assert exc.value.code == "source_missing"


def test_item_with_only_a_web_source_follows_the_sources_of_its_stack():
    from aegisflow.library.loader import _digest, references

    files, digest = real_files()
    refs = {ref.id: ref for ref in references(parse(files, digest))}
    path = "stacks/fastapi/cases/04.json"
    case = json.loads(files[path])
    assert [source["source_digest"] for source in case["sources"]] == [None]
    stack = json.loads(files["stacks/fastapi/stack.yaml"])
    assert refs[case["id"]].source_digests == tuple(sorted(set(stack["source_digests"].values())))
    files["stacks/fastapi/stack.yaml"] = json.dumps({**stack, "source_digests": {}})
    with pytest.raises(LibraryError) as exc:
        references(parse(files, _digest(files)))
    assert exc.value.code == "source_missing"


def test_file_swapped_for_symlink_between_listing_and_reading(tmp_path, monkeypatch):
    import aegisflow.library.loader as loader

    folder = tmp_path / "library"
    folder.mkdir()
    (folder / "a").write_text("a", encoding="utf-8")
    (tmp_path / "outside").write_text("outside", encoding="utf-8")
    original = loader.os.stat

    def swap(path, *args, **kwargs):
        result = original(path, *args, **kwargs)
        if path == "a":
            (folder / "a").unlink()
            (folder / "a").symlink_to(tmp_path / "outside")
        return result

    monkeypatch.setattr(loader.os, "stat", swap)
    with pytest.raises(LibraryError) as exc:
        read_library(folder)
    assert exc.value.code == "read_error"


def test_install_folder_may_be_reached_through_a_symlink(tmp_path):
    (tmp_path / "real/library").mkdir(parents=True)
    (tmp_path / "real/library/a").write_text("a", encoding="utf-8")
    (tmp_path / "current").symlink_to(tmp_path / "real", target_is_directory=True)
    assert read_library(tmp_path / "current/library") == read_library(tmp_path / "real/library")


def test_total_size_count_and_secret_are_refused(tmp_path, monkeypatch):
    import aegisflow.library.loader as loader

    for n in range(9):
        (tmp_path / f"f{n}").write_bytes(b"x" * 1048576)
    with pytest.raises(LibraryError) as exc:
        read_library(tmp_path)
    assert exc.value.code == "limit"
    for n in range(9):
        (tmp_path / f"f{n}").unlink()
    token = "gh" + "p_" + "a1B2" * 9
    (tmp_path / "note").write_text(token, encoding="utf-8")
    with pytest.raises(LibraryError) as exc:
        read_library(tmp_path)
    assert exc.value.code == "secret" and token not in repr(exc.value)
    with pytest.raises(LibraryError) as exc:
        parse({"note": token}, loader._digest({"note": token}))
    assert exc.value.code == "secret"
    many = {f"n{n}": "" for n in range(4097)}
    with pytest.raises(LibraryError) as exc:
        parse(many, loader._digest(many))
    assert exc.value.code == "limit"
    (tmp_path / "note").unlink()
    for n in range(4097):
        (tmp_path / f"n{n}").touch()
    with pytest.raises(LibraryError) as exc:
        read_library(tmp_path)
    assert exc.value.code == "limit"


def test_folder_name_missing_dependency_and_unknown_rule():
    from aegisflow.library.loader import _digest

    for path, key, value, code in (
        ("stacks/nodejs/stack.yaml", "id", "other", "id_folder"),
        ("stacks/nodejs/stack.yaml", "requires", ["absent"], "requires"),
    ):
        files, _ = real_files()
        files[path] = json.dumps({**json.loads(files[path]), key: value})
        with pytest.raises(LibraryError) as exc:
            parse(files, _digest(files))
        assert exc.value.code == code
    files, _ = real_files()
    path = "stacks/typescript/checks.json"
    checks = json.loads(files[path])
    checks[0]["rule_ids"] = ["absent"]
    files[path] = json.dumps(checks)
    with pytest.raises(LibraryError) as exc:
        parse(files, _digest(files))
    assert (exc.value.code, exc.value.path) == ("invalid", path)


def test_cache_keeps_four_releases():
    from types import SimpleNamespace

    import aegisflow.library.loader as loader

    loader.clear_cache()
    files, _ = real_files()
    loaded = []
    for n in range(5):
        changed = {**files, "stacks/nodejs/review.md": files["stacks/nodejs/review.md"] + f"\n{n}"}
        digest = loader._digest(changed)
        row = SimpleNamespace(digest=digest, content={"files": changed})
        loaded.append((row, digest, loader.load(row, digest)))
    assert len(loader._cache) == 4
    assert loader.load(*loaded[4][:2]) is loaded[4][2]
    assert loader.load(*loaded[0][:2]) is not loaded[0][2]
    assert loader.load(*loaded[0][:2]) == loaded[0][2]
    loader.clear_cache()


def test_deep_and_large_json_refused():
    from aegisflow.library.loader import _digest

    files, _ = real_files()
    for invalid in ("[" * 3000 + "]" * 3000, "9" * 5000):
        files["format.json"] = invalid
        with pytest.raises(LibraryError) as exc:
            parse(files, _digest(files))
        assert exc.value.code == "invalid"


def test_duplicate_ids_and_unlisted_case():
    from aegisflow.library.loader import _digest

    files, _ = real_files()
    manifest_path = "stacks/nodejs/stack.yaml"
    manifest = json.loads(files[manifest_path])
    manifest["cases"] = manifest["cases"][1:]
    files[manifest_path] = json.dumps(manifest)
    with pytest.raises(LibraryError) as exc:
        parse(files, _digest(files))
    assert exc.value.code == "invalid"
    files, _ = real_files()
    check_path = "stacks/nodejs/checks.json"
    checks = json.loads(files[check_path])
    checks[1]["id"] = checks[0]["id"]
    files[check_path] = json.dumps(checks)
    with pytest.raises(LibraryError) as exc:
        parse(files, _digest(files))
    assert exc.value.code == "duplicate_id"


def test_references_are_sorted_and_immutable():
    from aegisflow.library.loader import references

    files, digest = real_files()
    content = parse(files, digest)
    refs = references(content)
    assert len({ref.id for ref in refs}) == len(refs)
    assert all(ref.source_digests == tuple(sorted(set(ref.source_digests))) for ref in refs)
    assert all(ref.parent_digests == tuple(sorted(set(ref.parent_digests))) for ref in refs)
    from typing import Any, cast

    with pytest.raises(TypeError):
        cast(Any, content.stacks[0].metadata.source_digests)["x"] = "a" * 64
