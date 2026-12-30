import hashlib

import pytest
from sqlalchemy import func, select, update

from aegisflow.api.blobs import BlobStore
from aegisflow.db import tables


@pytest.fixture
def sample(engine, settings, member_project, seed_gate, add_artifact, signed_in):
    project = member_project("Artifact routes")
    gate = seed_gate(project)
    data = b"<html>safe</html>"
    digest = BlobStore(settings.data_dir).write(data)
    artifact_id = add_artifact(gate, "diff", None, blob_sha256=digest, sha256=digest, size_bytes=len(data))
    return project, gate, artifact_id, data


def download(client, sample):
    project, _, artifact_id, _ = sample
    return client.get(f"/api/v1/projects/{project}/artifacts/{artifact_id}")


def test_one_changed_byte_is_detected_on_download(client, sample, settings):
    data = sample[3]
    digest = hashlib.sha256(data).hexdigest()
    path = settings.data_dir / "sha256" / digest[:2] / digest
    path.chmod(0o600)
    path.write_bytes(b"X" + data[1:])
    response = download(client, sample)
    assert response.status_code == 409
    assert response.json()["code"] == "artifact_corrupt"
    assert data not in response.content


def test_other_project_cannot_download_by_id(client, sample, member_project):
    other = member_project("Other")
    result = client.get(f"/api/v1/projects/{other}/artifacts/{sample[2]}")
    missing = client.get(f"/api/v1/projects/{other}/artifacts/missing")
    nul = client.get(f"/api/v1/projects/{other}/artifacts/%00")
    assert result.status_code == missing.status_code == nul.status_code == 404
    assert [{k: v for k, v in x.json().items() if k != "trace_id"} for x in (result, missing, nul)].count(
        {k: v for k, v in missing.json().items() if k != "trace_id"}
    ) == 3


def test_html_is_downloaded_as_attachment_with_strict_csp(client, sample):
    response = download(client, sample)
    assert response.status_code == 200
    assert response.content == sample[3]
    assert response.headers["content-type"] == "application/octet-stream"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["content-disposition"].startswith("attachment;")
    assert response.headers["content-security-policy"] == "default-src 'none'; sandbox"
    assert response.headers["cache-control"] == "no-store"
    assert int(response.headers["content-length"]) == len(sample[3])


def test_read_releases_connection(client, sample, engine, monkeypatch, db):
    db.close()
    original = BlobStore.open

    def checked(store, digest):
        assert engine.pool.checkedout() == 0
        return original(store, digest)

    monkeypatch.setattr(BlobStore, "open", checked)
    assert download(client, sample).content == sample[3]


def test_paging_equal_times_and_no_writes(client, sample, engine, add_artifact):
    project, gate, artifact_id, _ = sample
    second = add_artifact(gate, "diff", None)
    with engine.begin() as conn:
        created = conn.scalar(select(tables.artifact.c.created_at).where(tables.artifact.c.id == artifact_id))
        conn.execute(update(tables.artifact).where(tables.artifact.c.id == second).values(created_at=created))
        before = [
            conn.scalar(select(func.count()).select_from(t))
            for t in (tables.event, tables.outbox, tables.audit_log)
        ]
    url = f"/api/v1/projects/{project}/requests/{gate.request_id}/artifacts"
    items = []
    cursor = None
    while True:
        response = client.get(url, params={"limit": 1, **({"cursor": cursor} if cursor else {})})
        assert response.status_code == 200
        body = response.json()
        items.extend(body["items"])
        cursor = body["nextCursor"]
        if cursor is None:
            break
    ids = [item["data"]["id"] for item in items]
    assert artifact_id in ids and second in ids and len(ids) == len(set(ids))
    assert ids.index(max(artifact_id, second)) < ids.index(min(artifact_id, second))
    assert all("content" not in item and "sizeBytes" in item and "etag" in item for item in items)
    assert download(client, sample).status_code == 200
    with engine.connect() as conn:
        assert before == [
            conn.scalar(select(func.count()).select_from(t))
            for t in (tables.event, tables.outbox, tables.audit_log)
        ]


@pytest.mark.parametrize("damage", ["missing", "short", "long", "symlink"])
def test_corrupt_blob_is_never_returned(client, sample, settings, tmp_path, damage):
    digest = hashlib.sha256(sample[3]).hexdigest()
    path = settings.data_dir / "sha256" / digest[:2] / digest
    path.chmod(0o600)
    if damage == "missing":
        path.unlink()
    elif damage == "symlink":
        path.unlink()
        target = tmp_path / "target"
        target.write_bytes(sample[3])
        path.symlink_to(target)
    else:
        path.write_bytes(sample[3][:-1] if damage == "short" else sample[3] + b"x")
    response = download(client, sample)
    assert response.status_code == 409 and response.json()["code"] == "artifact_corrupt"
    assert sample[3] not in response.content


def test_filename_and_schema_type(client, sample, engine):
    project, _, artifact_id, _ = sample
    with engine.begin() as conn:
        conn.execute(
            update(tables.artifact)
            .where(tables.artifact.c.id == artifact_id)
            .values(kind="plan", id='x"\r\n-é')
        )
    response = client.get(f"/api/v1/projects/{project}/artifacts/x%22%0D%0A-%C3%A9")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.headers["content-disposition"] == 'attachment; filename="plan-x___-_"'


def test_missing_requests_and_session(client, sample, member_project):
    project, gate, _, _ = sample
    other = member_project("Separate")
    urls = [
        f"/api/v1/projects/{project}/requests/missing/artifacts",
        f"/api/v1/projects/{other}/requests/{gate.request_id}/artifacts",
        f"/api/v1/projects/{project}/requests/%00/artifacts",
    ]
    results = [client.get(url) for url in urls]
    assert all(r.status_code == 404 for r in results)
    assert len({(r.json()["code"], r.json()["message"]) for r in results}) == 1
    client.cookies.clear()
    assert client.get(urls[0]).status_code == 401
    assert download(client, sample).status_code == 401


def test_untrusted_kind_is_safe_in_filename(client, sample, engine):
    with engine.begin() as conn:
        conn.execute(
            update(tables.artifact).where(tables.artifact.c.id == sample[2]).values(kind='bad"\r\n-é')
        )
    response = download(client, sample)
    assert response.status_code == 200
    assert response.headers["content-disposition"] == f'attachment; filename="bad___-_-{sample[2]}"'
    assert response.headers["content-type"] == "application/octet-stream"
