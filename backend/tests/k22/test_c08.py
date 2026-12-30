"""Nhập, chứng minh bằng biên lai và duyệt bản phát hành của thư viện."""

import importlib.util
import json
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import insert, select, text

from aegisflow.db import tables as t
from aegisflow.library import lifecycle
from aegisflow.library.lifecycle import LifecycleError, approve, import_release, prepare, released
from aegisflow.library.loader import LibraryError, clear_cache, load
from aegisflow.library.receipts import samples, subject_digest, verify
from tests.api import conftest as api_fixtures
from tests.k22.library_support import PINS, copy_unproven, encode, prove, receipt_for

database_url = api_fixtures.database_url
engine = api_fixtures.engine
db = api_fixtures.db

ROOT = Path(__file__).resolve().parents[3]
OWNER = "c08-owner"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = tmp_path / "library"
    copy_unproven(ROOT / "library", folder)
    return folder


@pytest.fixture
def owner(db: Any) -> str:
    with db.begin():
        db.execute(insert(t.actor).values(id=OWNER, kind="owner", name="owner"))
    return OWNER


def refused(code: str, call: Any) -> Any:
    with pytest.raises(LibraryError) as error:
        call()
    assert error.value.code == code
    return error.value


CHECK: dict[str, Any] = {
    "id": "check",
    "argv": ["node"],
    "receipt": None,
    "tool_digest": None,
    "image_digest": None,
    "config_digest": None,
    "positive": ["a"],
    "negative": ["b"],
    "exceptions": ["c"],
}
FILES = {"a": "ok", "b": "// library-expected: rule\nbad", "c": "ok"}


def test_proof_fields_do_not_change_the_subject_and_everything_else_does() -> None:
    assert subject_digest({**CHECK, **PINS, "receipt": "a" * 64}) == subject_digest(CHECK)
    assert subject_digest({**CHECK, "argv": ["other"]}) != subject_digest(CHECK)
    case = {"id": "x", "title": "t", "state": "draft", "verification": None}
    assert subject_digest({**case, "state": "verified", "verification": {}}) == subject_digest(case)
    assert subject_digest({**case, "title": "u"}) != subject_digest(case)


@pytest.mark.parametrize("name", FILES)
def test_any_changed_sample_byte_makes_the_receipt_stale(name: str) -> None:
    data, digest = encode(receipt_for("check", CHECK, FILES))
    verify("check", CHECK, FILES, data, digest)
    verify("check", {**CHECK, **PINS, "receipt": digest}, FILES, data, digest)
    changed = {**FILES, name: FILES[name] + " "}
    refused("receipt_stale", lambda: verify("check", CHECK, changed, data, digest))


def test_a_receipt_proves_only_its_item_as_it_was_run() -> None:
    receipt = receipt_for("check", CHECK, FILES)
    runs = receipt["samples"]

    def attempt(code: str, value: Any, item: dict[str, Any] = CHECK) -> None:
        data, digest = encode(value)
        refused(code, lambda: verify("check", item, FILES, data, digest))

    attempt("receipt_stale", receipt, {**CHECK, "id": "other"})
    attempt("receipt_stale", receipt, {**CHECK, "argv": ["other"]})
    attempt("receipt_stale", receipt, {**CHECK, "tool_digest": "9" * 64})
    attempt("receipt_stale", {**receipt, "samples": runs[:-1]})
    attempt("receipt_stale", {**receipt, "samples": [*runs, runs[0]]})
    attempt("receipt_stale", {**receipt, "samples": [{**runs[0], "expected": "x"}, *runs[1:]]})
    attempt("receipt_failed", {**receipt, "samples": [{**runs[0], "accepted": False}, *runs[1:]]})
    attempt("receipt_failed", {**receipt, "samples": [{**runs[0], "accepted": "yes"}, *runs[1:]]})
    attempt("receipt_failed", {**receipt, "accepted": 1})
    for broken in ([], "x", {**receipt, "extra": 1}, {**receipt, "format_version": "2"}):
        attempt("receipt_invalid", broken)
    attempt("receipt_invalid", {**receipt, "samples": [1]})
    data, digest = encode(receipt)
    refused("receipt_changed", lambda: verify("check", CHECK, FILES, data + b" ", digest))
    refused("receipt_missing", lambda: verify("check", CHECK, FILES, b"", digest))


def test_prepare_accepts_missing_proof_but_no_false_proof(root: Path) -> None:
    bare = prepare(root)
    assert bare.receipts == {} and bare.unproven
    prove(root)
    full = prepare(root)
    assert full.unproven == () and set(full.receipts) == set(bare.unproven)
    assert full.digest != bare.digest
    names = sorted(full.receipts)[:2]
    for name in names:
        path = root / "receipts" / f"{full.receipts[name]}.json"
        path.write_bytes(path.read_bytes() + b" ")
    error = refused("receipt_invalid", lambda: prepare(root))
    assert error.ids == tuple(names)


def test_a_receipt_behind_a_symlink_is_not_read(root: Path, tmp_path: Path) -> None:
    prove(root)
    name, digest = sorted(prepare(root).receipts.items())[0]
    path = root / "receipts" / f"{digest}.json"
    outside = tmp_path / "outside.json"
    path.rename(outside)
    assert name in refused("receipt_invalid", lambda: prepare(root)).ids
    path.symlink_to(outside)
    # Bộ nạp từ chối symlink ở mọi nơi trong thư viện, kể cả thư mục nó không đọc.
    refused("symlink", lambda: prepare(root))
    refused("receipt_missing", lambda: lifecycle._receipt(root, digest))


def test_state_follows_the_proof(root: Path, db: Any, owner: str) -> None:
    with db.begin():
        draft = import_release(db, prepare(root), owner)
    assert (draft.state, draft.version, draft.revision) == ("draft", "r1", 1)
    refused("not_verified", lambda: approve(db, draft.digest, 1, owner))
    db.rollback()
    prove(root, cases=False)
    with db.begin():
        verified = import_release(db, prepare(root), owner)
        assert verified.unproven and verified.version == "r2"
        assert verified.state == "verified"
        assert import_release(db, prepare(root), owner) == verified
    assert db.scalar(select(t.library_release.c.receipt_digest).where(t.library_release.c.version == "r2"))
    refused("missing", lambda: released(db, verified.digest))
    refused("missing", lambda: approve(db, "f" * 64, 1, owner))


def test_approval_needs_the_present_revision_and_is_repeatable(root: Path, db: Any, owner: str) -> None:
    prove(root)
    with db.begin():
        release = import_release(db, prepare(root), owner)
        refused("stale", lambda: approve(db, release.digest, 2, owner))
        approved = approve(db, release.digest, 1, owner)
        assert (approved.state, approved.revision) == ("approved", 2)
        assert approve(db, release.digest, 2, owner) == approved
        refused("stale", lambda: approve(db, release.digest, 1, owner))
        assert released(db, release.digest) == approved
    # Bản đã lưu không cần thư mục trên đĩa nữa.
    shutil.rmtree(root)
    clear_cache()
    assert load(db, release.digest).stacks


def test_audit_names_the_action_without_content(root: Path, db: Any, owner: str) -> None:
    prove(root)
    with db.begin():
        release = import_release(db, prepare(root), owner)
        import_release(db, prepare(root), owner)
        approve(db, release.digest, 1, owner)
        approve(db, release.digest, 2, owner)
    rows = db.execute(select(t.audit_log).where(t.audit_log.c.action.like("library.%"))).all()
    assert [r.action for r in rows] == ["library.import", "library.approve"]
    assert set(rows[0].detail) == {"digest", "items", "proven", "unproven"}
    assert set(rows[1].detail) == {"digest", "items"}
    assert str(root) not in str(rows)


def test_altered_content_is_not_approved(root: Path, db: Any, owner: str) -> None:
    prove(root)
    with db.begin():
        release = import_release(db, prepare(root), owner)
        db.execute(text("ALTER TABLE library_release DISABLE TRIGGER library_release_immutable"))
        db.execute(
            text(
                "UPDATE library_release SET content=jsonb_set(content,'{files,foundation/rules.md}','\"x\"')"
            )
        )
        db.execute(text("ALTER TABLE library_release ENABLE TRIGGER library_release_immutable"))
    with pytest.raises(LibraryError):
        approve(db, release.digest, 1, owner)


def revoke(conn: Any, source: str, reason: str) -> None:
    conn.execute(
        insert(t.library_revocation).values(source_digest=source, reason=reason, revision=1, actor_id=OWNER)
    )


@pytest.mark.parametrize("reason", ["rights", "outdated"])
def test_revoked_sources_block_approval_and_show_after_it(
    root: Path, db: Any, owner: str, reason: str
) -> None:
    prove(root)
    candidate = prepare(root)
    source = next(r for r in candidate.references if r.kind == "case").source_digests[0]
    hit = tuple(
        sorted(r.id for r in candidate.references if source in (*r.source_digests, *r.parent_digests))
    )
    with db.begin():
        release = import_release(db, candidate, owner)
        point = db.begin_nested()
        revoke(db, source, reason)
        assert refused("library_revoked", lambda: approve(db, release.digest, 1, owner)).ids == hit
        point.rollback()
        approve(db, release.digest, 1, owner)
        revoke(db, source, reason)
        seen = released(db, release.digest)
    other = "outdated" if reason == "rights" else "rights"
    assert getattr(seen, reason) == hit and getattr(seen, other) == ()


def together(engine: Any, *calls: Any) -> list[Any]:
    barrier = threading.Barrier(len(calls))

    def run(call: Any) -> Any:
        with engine.begin() as conn:
            barrier.wait(10)
            return call(conn)

    with ThreadPoolExecutor(len(calls)) as pool:
        return [f.result(30) for f in [pool.submit(run, c) for c in calls]]


def test_concurrent_imports_make_one_row_or_two_versions(
    root: Path, engine: Any, db: Any, owner: str
) -> None:
    first = prepare(root)
    same = together(engine, *[lambda c: import_release(c, first, owner)] * 2)
    assert same[0] == same[1]
    prove(root, cases=False)
    second = prepare(root)
    prove(root)
    third = prepare(root)
    pair = together(
        engine, lambda c: import_release(c, second, owner), lambda c: import_release(c, third, owner)
    )
    assert {p.version for p in pair} == {"r2", "r3"}
    assert db.scalar(text("SELECT count(*) FROM library_release")) == 3


def test_approval_waits_for_a_running_revocation(root: Path, engine: Any, db: Any, owner: str) -> None:
    prove(root)
    candidate = prepare(root)
    with db.begin():
        release = import_release(db, candidate, owner)
    source = candidate.references[0].source_digests[0]

    def attempt() -> str:
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL application_name='c08-approve'"))
            try:
                return approve(conn, release.digest, 1, owner).state
            except LifecycleError as error:
                return error.code

    with ThreadPoolExecutor(1) as pool, engine.begin() as holder:
        lifecycle._lock(holder)
        revoke(holder, source, "rights")
        waiting = pool.submit(attempt)
        query = text(
            "SELECT count(*) FROM pg_stat_activity "
            "WHERE application_name='c08-approve' AND wait_event='advisory'"
        )
        for _ in range(200):
            with engine.connect() as watcher:
                if watcher.scalar(query):
                    break
            threading.Event().wait(0.02)
        else:
            pytest.fail("duyệt không chờ khóa")
        holder.commit()
        assert waiting.result(20) == "library_revoked"


def test_samples_match_runner_for_check_and_cases():
    root = ROOT
    spec = importlib.util.spec_from_file_location(
        "sample_runner_c08", root / "tools/library/sample_runner.py"
    )
    assert spec and spec.loader
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    checked = False
    for base in sorted((root / "library/stacks").iterdir()):
        manifest = json.loads((base / "stack.yaml").read_text())
        checks = json.loads((base / manifest["checks_path"]).read_text())
        if checks and not checked:
            item = checks[0]
            files = {
                name: (base / name).read_text()
                for kind in ("positive", "negative", "exceptions")
                for name in item[kind]
            }
            actual = samples("check", item, files)
            for sample in actual:
                assert sample.samples_digest == runner.sha(
                    runner.canonical({sample.target: files[sample.target]})
                )
                assert sample.expected == (
                    runner.expected_header(files[sample.target]) if sample.kind == "negative" else None
                )
            checked = True
        case_paths = sorted((base / "cases").glob("*.json"))
        if case_paths:
            item = json.loads(case_paths[0].read_text())
            test = item["test_template"]
            if test is None:
                continue
            body = (base / test).read_text()
            actual = samples("case", item, {test: body})
            for sample in actual:
                assert sample.samples_digest == runner.sha(
                    runner.canonical({**item[sample.kind], test: body})
                )
                assert sample.expected == (runner.expected_header(body) if sample.kind == "before" else None)
    assert checked
