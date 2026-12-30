from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import insert

from aegisflow.api.blobs import BlobStore
from aegisflow.contracts.artifacts import Prototype
from aegisflow.contracts.entities import ErrorKind
from aegisflow.db import tables as t
from tests.api.conftest import artifact_row
from tests.design.test_baselines import png
from tests.orchestration.design_stage_support import _invoke, _passed_run, _stage_data


def test_design_stage_lost_lease_writes_no_baseline_or_files(
    db, engine, make_project, make_request, bind_repository, tmp_path, monkeypatch
):
    from sqlalchemy import func, select, update

    project = make_project("design-lease")
    request = make_request(project, status="running")
    bind_repository(project)
    store = BlobStore(tmp_path / "store")
    registry, data, _ = _stage_data(engine, project, request, store)
    output = tmp_path / "output"
    output.mkdir()

    def lose_lease(**_):
        with engine.begin() as conn:
            conn.execute(update(t.attempt).where(t.attempt.c.id == data.attempt_id).values(holds_write=False))
        return _passed_run(png())

    result = _invoke(engine, store, registry, data, tmp_path, output, lose_lease, monkeypatch=monkeypatch)
    assert result.error_kind == ErrorKind.STALE_REVISION
    assert list(output.iterdir()) == []
    assert db.scalar(select(func.count()).select_from(t.ui_baseline)) == 0


def test_design_stage_rejects_blob_bytes_that_do_not_match_digest(
    db, engine, make_project, make_request, bind_repository, tmp_path, monkeypatch
):
    project = make_project("design-corrupt")
    request = make_request(project, status="running")
    bind_repository(project)
    store = BlobStore(tmp_path / "store")
    registry, data, _ = _stage_data(engine, project, request, store)
    prototype = Prototype.model_validate_json(data.artifacts["prototype"].content)
    path = store._path(prototype.patch_sha256)
    path.chmod(0o600)
    path.write_bytes(b"changed")
    output = tmp_path / "output"
    output.mkdir()
    calls = []
    result = _invoke(
        engine,
        store,
        registry,
        data,
        tmp_path,
        output,
        lambda **kwargs: calls.append(kwargs),
        monkeypatch=monkeypatch,
    )
    assert result.error_kind == ErrorKind.ARTIFACT_INVALID
    assert calls == []
    assert list(output.iterdir()) == []


@pytest.mark.parametrize("state", ["failed", "superseded"])
def test_design_stage_rejects_patch_from_failed_or_superseded_run(
    db, engine, make_project, make_request, bind_repository, tmp_path, monkeypatch, state
):
    from sqlalchemy import update

    project = make_project("design-ineligible")
    request = make_request(project, status="running")
    bind_repository(project)
    store = BlobStore(tmp_path / "store")
    registry, data, patch_run = _stage_data(engine, project, request, store)
    with engine.begin() as conn:
        conn.execute(
            update(t.stage_run)
            .where(t.stage_run.c.id == patch_run)
            .values(status="failed" if state == "failed" else "succeeded", reason=state)
        )
    output = tmp_path / "output"
    output.mkdir()
    calls = []
    result = _invoke(
        engine,
        store,
        registry,
        data,
        tmp_path,
        output,
        lambda **kwargs: calls.append(kwargs),
        monkeypatch=monkeypatch,
    )
    assert result.error_kind == ErrorKind.ARTIFACT_INVALID
    assert calls == []


def test_design_stage_rejects_patch_from_another_request(
    db, engine, make_project, make_request, bind_repository, tmp_path, monkeypatch
):
    from sqlalchemy import delete

    project = make_project("design-request-scope")
    request = make_request(project, status="running")
    other_request = make_request(project, status="running")
    bind_repository(project)
    store = BlobStore(tmp_path / "store")
    registry, data, patch_run = _stage_data(engine, project, request, store)
    prototype = Prototype.model_validate_json(data.artifacts["prototype"].content)
    other_run, other_attempt = uuid4().hex, uuid4().hex
    patch_stage = next(
        key
        for key, item in registry.stages.items()
        if {output.name for output in item.outputs} >= {"patch", "prototype"}
    )
    with engine.begin() as conn:
        conn.execute(delete(t.artifact).where(t.artifact.c.stage_run_id == patch_run))
        conn.execute(
            insert(t.stage_run).values(
                project_id=project,
                request_id=other_request,
                id=other_run,
                stage_id=patch_stage,
                scope="request",
                revision=1,
                status="succeeded",
            )
        )
        conn.execute(
            insert(t.attempt).values(
                project_id=project,
                request_id=other_request,
                stage_run_id=other_run,
                id=other_attempt,
                generation=1,
                policy_epoch=0,
                ended_at=datetime(2026, 12, 24, tzinfo=UTC),
            )
        )
        conn.execute(
            insert(t.artifact).values(
                **artifact_row(
                    project,
                    other_request,
                    other_run,
                    other_attempt,
                    "patch",
                    blob_sha256=prototype.patch_sha256,
                    sha256=prototype.patch_sha256,
                    size_bytes=1,
                    base_sha=data.base_sha,
                    media_type="text/x-diff",
                )
            )
        )
    output = tmp_path / "output"
    output.mkdir()
    calls = []
    result = _invoke(
        engine,
        store,
        registry,
        data,
        tmp_path,
        output,
        lambda **kwargs: calls.append(kwargs),
        monkeypatch=monkeypatch,
    )
    assert result.error_kind == ErrorKind.ARTIFACT_INVALID
    assert calls == []
