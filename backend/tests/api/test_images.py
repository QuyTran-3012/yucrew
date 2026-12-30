import hashlib

import pytest

from aegisflow.api.blobs import BlobStore
from aegisflow.design.shots import pack_shots


@pytest.mark.parametrize("kind", ["design_check", "browser_qa"])
def test_report_image_and_headers(
    client, db, engine, settings, signed_in, member_project, seed_gate, add_artifact, monkeypatch, kind
):
    project = member_project("images")
    seeded = seed_gate(project)
    image = b"\x89PNG\r\n\x1a\nimage"
    digest = hashlib.sha256(image).hexdigest()
    content = (
        {"screenshots": [{"sha256": digest}]}
        if kind == "design_check"
        else {"routes": [{"screenshot": {"sha256": digest}}]}
    )
    add_artifact(seeded, kind, content)
    archive = pack_shots({"x": image})
    blob = BlobStore(settings.data_dir).write(archive)
    add_artifact(seeded, "screenshots", None, blob_sha256=blob, size_bytes=len(archive))
    url = f"/api/v1/projects/{project}/requests/{seeded.request_id}/images/{digest}"
    original_open = BlobStore.open
    checked_out = engine.pool.checkedout()

    def check_connection(store, sha):
        assert engine.pool.checkedout() == checked_out
        return original_open(store, sha)

    monkeypatch.setattr(BlobStore, "open", check_connection)
    response = client.get(url)
    assert response.status_code == 200
    assert response.content == image
    assert response.headers["content-type"] == "image/png"
    assert response.headers["content-disposition"] == f'inline; filename="{digest}.png"'
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["content-security-policy"] == "default-src 'none'; sandbox"
    assert response.headers["cross-origin-resource-policy"] == "same-origin"
    assert response.headers["cache-control"] == "no-store"
    assert client.get(url.replace(digest, "bad")).status_code == 404


def test_baseline_and_scope(client, db, engine, settings, signed_in, member_project, make_request):
    from sqlalchemy import insert

    from aegisflow.db import tables as t

    project = member_project("baseline")
    request = make_request(project)
    other = make_request(project)
    other_project = member_project("other")
    other_request = make_request(other_project)
    image = b"\x89PNG\r\n\x1a\nreference"
    digest = BlobStore(settings.data_dir).write(image)
    with engine.begin() as conn:
        conn.execute(
            insert(t.ui_baseline).values(
                project_id=project,
                id="base",
                request_id=request,
                source="provided",
                base_sha="a" * 40,
                environment={},
                environment_digest="b" * 64,
                digest="c" * 64,
            )
        )
        conn.execute(
            insert(t.ui_baseline_image).values(
                project_id=project,
                baseline_id="base",
                key="key",
                sha256=digest,
                size_bytes=len(image),
                width=1,
                height=1,
            )
        )

    def url(p, r, sha=digest):
        return f"/api/v1/projects/{p}/requests/{r}/images/{sha}"

    assert client.get(url(project, request)).content == image
    assert client.get(url(project, other)).status_code == 404
    assert client.get(url(other_project, other_request)).status_code == 404
    plan = BlobStore(settings.data_dir).write(b"plan")
    assert client.get(url(project, request, plan)).status_code == 404
    client.cookies.clear()
    assert client.get(url(project, request)).status_code == 401


@pytest.mark.parametrize("case", ["unnamed", "missing", "changed", "not_png", "fake"])
def test_report_rejects_invalid_images(
    client, db, settings, signed_in, member_project, seed_gate, add_artifact, case
):
    project = member_project("invalid-images")
    seeded = seed_gate(project)
    image = b"\x89PNG\r\n\x1a\nimage" if case != "not_png" else b"not png"
    digest = hashlib.sha256(image).hexdigest()
    report_digest = "f" * 64 if case == "unnamed" else digest
    add_artifact(seeded, "design_check", {"screenshots": [{"sha256": report_digest}]})
    archive = (
        b"fake output" if case == "fake" else pack_shots({"x": b"other" if case == "missing" else image})
    )
    store = BlobStore(settings.data_dir)
    blob = store.write(archive)
    add_artifact(seeded, "screenshots", None, blob_sha256=blob, size_bytes=len(archive))
    if case == "changed":
        path = store._path(blob)
        path.chmod(0o600)
        path.write_bytes(archive.replace(image, b"\x89PNG\r\n\x1a\nwrong"))
    url = f"/api/v1/projects/{project}/requests/{seeded.request_id}/images/{digest}"
    assert client.get(url).status_code == (404 if case in ("unnamed", "fake") else 409)


def test_images_of_another_attempt_are_not_used(
    client, db, engine, settings, signed_in, member_project, seed_gate, add_artifact
):
    from sqlalchemy import insert, select

    from aegisflow.db import tables as t

    project = member_project("attempts")
    seeded = seed_gate(project)
    image = b"\x89PNG\r\n\x1a\nimage"
    digest = hashlib.sha256(image).hexdigest()
    add_artifact(seeded, "design_check", {"screenshots": [{"sha256": digest}]})
    with engine.begin() as conn:
        first = conn.execute(
            select(t.attempt)
            .join(t.artifact, t.artifact.c.attempt_id == t.attempt.c.id)
            .where(t.artifact.c.request_id == seeded.request_id, t.artifact.c.kind == "design_check")
        ).one()
        columns = {c.name for c in t.attempt.columns if c.computed is None}
        row = {name: value for name, value in first._mapping.items() if name in columns}
        row.update(id="second-attempt", generation=first.generation + 1)
        conn.execute(insert(t.attempt).values(row))
    archive = pack_shots({"x": image})
    blob = BlobStore(settings.data_dir).write(archive)
    add_artifact(
        seeded, "screenshots", None, blob_sha256=blob, size_bytes=len(archive), attempt_id="second-attempt"
    )
    url = f"/api/v1/projects/{project}/requests/{seeded.request_id}/images/{digest}"
    assert client.get(url).status_code == 404
