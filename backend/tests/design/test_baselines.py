import hashlib
import struct
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Barrier

import pytest
from psycopg import DatabaseError
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from aegisflow.api.blobs import BlobStore
from aegisflow.db import tables as t
from aegisflow.design.baselines import (
    CaptureEnvironment,
    capture_environment,
    comparable,
    insert_baseline,
    load_baseline,
    missing_keys,
    prepare_baseline,
    read_image,
)
from aegisflow.design.browser_image import BrowserImage
from aegisflow.design.errors import DesignRejected
from aegisflow.design.keys import comparison_key
from aegisflow.design.ui_config import UiConfig
from tests.api.conftest import *  # noqa: F401, F403


def png(width=2, height=3):
    return (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
        + struct.pack(">II", width, height)
        + b"\x08\x02\x00\x00\x00"
        + bytes(4)
    )


def environment():
    config = UiConfig(
        build=("true",),
        start=("true",),
        port=8000,
        ready_path="/",
        locale="en",
        theme="light",
        timezone="UTC",
        now=datetime(2026, 1, 1, tzinfo=UTC),
        states={},
    )
    return capture_environment(BrowserImage("sha256:" + "a" * 64, "Chrome test"), config)


def key(route="/", viewport="2x3", locale="en"):
    return comparison_key(route, "ready", viewport, locale, "light", "v1")


def prepared(store, **changes):
    return prepare_baseline(
        store,
        **(
            {"source": "design", "base_sha": "a" * 40, "environment": environment(), "images": {key(): png()}}
            | changes
        ),
    )


def test_digest_order_and_all_inputs(tmp_path):
    store = BlobStore(tmp_path)
    images = {key(): png(), key("/two"): png()}
    first = prepared(store, images=images)
    assert first.digest == prepared(store, images=dict(reversed(tuple(images.items())))).digest
    for changes in (
        {"images": {key(): png()[:-1] + b"x", key("/two"): png()}},
        {"images": {key(): png(), key("/three"): png()}},
        {"environment": environment().model_copy(update={"browser_version": "other"})},
        {"source": "base"},
        {"base_sha": "b" * 40},
    ):
        assert prepared(store, **changes).digest != first.digest
    assert isinstance(environment(), CaptureEnvironment)


@pytest.mark.parametrize(
    "changes,code",
    [
        ({"images": {}}, "baseline_empty"),
        ({"images": {key(str(i)): png() for i in range(65)}}, "ui_matrix_too_large"),
        ({"images": {"bad": png()}}, "baseline_key_invalid"),
        ({"images": {key(): b"bad"}}, "baseline_image_invalid"),
        ({"images": {key(locale="vi"): png()}}, "baseline_environment_mismatch"),
        ({"images": {key("/a"): png(), key("/z"): png(3, 3)}}, "baseline_image_invalid"),
        ({"images": {key(viewport="02x3"): png()}}, "baseline_key_invalid"),
        ({"images": {key(): png() + bytes(8388608)}}, "baseline_image_invalid"),
        ({"images": {key(viewport="10000x4001"): png(10000, 4001)}}, "baseline_image_invalid"),
        ({"source": "other"}, "baseline_environment_mismatch"),
        ({"base_sha": "invalid"}, "baseline_environment_mismatch"),
    ],
)
def test_rejected_set_writes_nothing(engine, db, tmp_path, changes, code):
    with pytest.raises(DesignRejected, match=code):
        prepared(BlobStore(tmp_path), **changes)
    assert tuple(tmp_path.iterdir()) == ()
    assert db.scalar(select(func.count()).select_from(t.ui_baseline)) == 0


def test_roundtrip_scope_hash_and_missing(engine, make_project, make_request, tmp_path):
    project = make_project("baseline")
    other = make_project("other")
    request = make_request(project)
    store = BlobStore(tmp_path)
    item = prepared(store)
    with engine.begin() as conn:
        baseline = insert_baseline(conn, item, project_id=project, request_id=request)
        assert insert_baseline(conn, item, project_id=project, request_id=request).id == baseline.id
        assert load_baseline(conn, project_id=project, request_id=request, digest=item.digest) == baseline
        assert load_baseline(conn, project_id=other, request_id=request, digest=item.digest) is None
    for invalid_project, invalid_request in ((other, request), (project, "missing")):
        with engine.begin() as conn, pytest.raises(DesignRejected, match="baseline_request_missing"):
            insert_baseline(conn, item, project_id=invalid_project, request_id=invalid_request)
    assert read_image(store, baseline, key()) == png()
    assert comparable(baseline, environment())
    assert not comparable(baseline, environment().model_copy(update={"browser_version": "other"}))
    assert missing_keys(baseline, (key(), key("/missing"))) == (key("/missing"),)
    with pytest.raises(DesignRejected, match="baseline_missing_key"):
        read_image(store, baseline, key("/missing"))
    path = store._path(hashlib.sha256(png()).hexdigest())
    path.chmod(0o600)
    path.write_bytes(b"tampered")
    with pytest.raises(DesignRejected, match="baseline_corrupt"):
        read_image(store, baseline, key())


def test_base_baseline_is_idempotent_per_base_and_preserves_old_digest(
    engine, make_project, make_request, tmp_path
):
    project = make_project("base-baseline")
    request = make_request(project)
    store = BlobStore(tmp_path)
    first = prepared(store, source="base")
    next_base = prepared(store, source="base", base_sha="b" * 40)
    with engine.begin() as conn:
        old = insert_baseline(conn, first, project_id=project, request_id=request)
        same = insert_baseline(conn, first, project_id=project, request_id=request)
        newer = insert_baseline(conn, next_base, project_id=project, request_id=request)
        assert old.id == same.id
        assert old.digest == same.digest and old.digest != newer.digest
        assert load_baseline(conn, project_id=project, request_id=request, digest=old.digest) == old
        assert load_baseline(conn, project_id=project, request_id=request, digest=newer.digest) == newer


@pytest.mark.parametrize("table", ["ui_baseline", "ui_baseline_image"])
@pytest.mark.parametrize("operation", ["UPDATE", "DELETE"])
def test_database_refuses_mutation(engine, make_project, make_request, tmp_path, table, operation):
    project = make_project("immutable")
    request = make_request(project)
    with engine.begin() as conn:
        insert_baseline(conn, prepared(BlobStore(tmp_path)), project_id=project, request_id=request)
    statement = (
        f"DELETE FROM {table}" if operation == "DELETE" else f"UPDATE {table} SET project_id = project_id"
    )
    with engine.begin() as conn, pytest.raises(DBAPIError) as error:
        conn.execute(text(statement))
    assert isinstance(error.value.orig, DatabaseError)
    assert error.value.orig.sqlstate == "55000"


def test_concurrent_identical_insert(engine, make_project, make_request, tmp_path):
    project = make_project("race")
    request = make_request(project)
    item = prepared(BlobStore(tmp_path))
    barrier = Barrier(2, timeout=10)

    def insert_one():
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL statement_timeout = '10s'"))
            barrier.wait()
            return insert_baseline(conn, item, project_id=project, request_id=request).id

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(insert_one) for _ in range(2)]
        ids = [future.result(timeout=20) for future in futures]
    assert ids[0] == ids[1]
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(t.ui_baseline)) == 1
        assert conn.scalar(select(func.count()).select_from(t.ui_baseline_image)) == 1


def test_load_detects_corrupt_row_digest(engine, make_project, make_request, tmp_path):
    from sqlalchemy import insert

    project = make_project("corrupt-row")
    request = make_request(project)
    item = prepared(BlobStore(tmp_path))
    wrong = "0" * 64
    with engine.begin() as conn:
        conn.execute(
            insert(t.ui_baseline).values(
                project_id=project,
                id="corrupt",
                request_id=request,
                source=item.source,
                base_sha=item.base_sha,
                environment=item.environment.model_dump(mode="json"),
                environment_digest=item.environment.digest,
                digest=wrong,
            )
        )
        conn.execute(
            insert(t.ui_baseline_image).values(
                project_id=project, baseline_id="corrupt", **item.images[0].model_dump()
            )
        )
        with pytest.raises(DesignRejected, match="baseline_corrupt"):
            load_baseline(conn, project_id=project, request_id=request, digest=wrong)


def test_explain_baseline_queries_200_by_20(engine, make_project, make_request, tmp_path, capsys):
    from sqlalchemy import event, insert

    from aegisflow.api.blobs import blob_references

    project = make_project("baseline-explain")
    request = make_request(project)
    store = BlobStore(tmp_path)
    rows, image_rows = [], []
    for index in range(200):
        item = prepared(store, base_sha=f"{index:040x}", images={key(f"/{n}"): png() for n in range(20)})
        rows.append(
            dict(
                project_id=project,
                id=str(index),
                request_id=request,
                source=item.source,
                base_sha=item.base_sha,
                environment=item.environment.model_dump(mode="json"),
                environment_digest=item.environment.digest,
                digest=item.digest,
            )
        )
        image_rows.extend(
            dict(project_id=project, baseline_id=str(index), **image.model_dump()) for image in item.images
        )
    with engine.begin() as conn:
        conn.execute(insert(t.ui_baseline), rows)
        conn.execute(insert(t.ui_baseline_image), image_rows)
        conn.execute(text("ANALYZE ui_baseline"))
        conn.execute(text("ANALYZE ui_baseline_image"))
    statements = []

    def collect(conn, cursor, statement, parameters, context, executemany):
        statements.append((statement, parameters))

    with engine.connect() as conn:
        event.listen(conn, "before_cursor_execute", collect)
        baseline = load_baseline(conn, project_id=project, request_id=request, digest=rows[-1]["digest"])
        references = blob_references(conn)
        event.remove(conn, "before_cursor_execute", collect)
        assert baseline is not None
        assert len(baseline.images) == 20
        assert len(references) == 4000
        assert len(statements) == 3
        plans = []
        for statement, parameters in statements:
            plan = conn.exec_driver_sql("EXPLAIN (ANALYZE, BUFFERS) " + statement, parameters).scalars().all()
            assert any("actual time=" in line for line in plan)
            plans.append("\n".join(plan))
        with capsys.disabled():
            print("\nBASELINE EXPLAIN 200x20\n" + "\n".join(plans))
            print("PostgreSQL " + conn.scalar(text("SHOW server_version")))


def test_capture_environment_uses_capture_source(monkeypatch):
    from aegisflow.design import browser

    monkeypatch.setattr(
        browser.Path, "read_text", lambda self: "deviceScaleFactor: 2, reducedMotion: 'no-preference'"
    )
    captured = environment()
    assert captured.device_scale_factor == 2
    assert captured.reduced_motion == "no-preference"


@pytest.mark.parametrize("size", [16384, 16385])
def test_environment_size_validated_before_blob_write(engine, make_project, make_request, tmp_path, size):
    import json

    project = make_project("environment-size")
    request = make_request(project)
    env = environment().model_copy(update={"browser_version": "x"})
    overhead = len(json.dumps(env.model_dump(mode="json"), ensure_ascii=False).encode()) - 1
    env = env.model_copy(update={"browser_version": "x" * (size - overhead)})
    store = BlobStore(tmp_path)
    if size > 16384:
        with pytest.raises(DesignRejected, match="baseline_environment_mismatch"):
            prepared(store, environment=env)
        assert tuple(tmp_path.iterdir()) == ()
    else:
        item = prepared(store, environment=env)
        with engine.begin() as conn:
            baseline = insert_baseline(conn, item, project_id=project, request_id=request)
            assert conn.scalar(text("SELECT octet_length(environment::text) FROM ui_baseline")) == size
            assert baseline.environment == env
