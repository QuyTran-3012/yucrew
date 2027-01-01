import json
import os

import pytest
from sqlalchemy import select

from aegisflow.api.blobs import BlobStore
from aegisflow.db import tables
from aegisflow.runtime.design_diagram import DiagramError
from aegisflow.runtime.design_diagram import render as render_box


@pytest.fixture
def diagram(client, signed_in, member_project, seed_gate, add_artifact, settings):
    project = member_project("Diagrams")
    gate = seed_gate(project)
    content = {
        "scope": "delta",
        "designer": "test",
        "stack": [],
        "components": [{"id": "api", "name": "<b>API</b>", "responsibility": "Serve requests"}],
        "connections": [],
        "data": [],
        "api": [],
        "layout": [],
        "decisions": [],
        "assumptions": [],
    }
    raw = json.dumps(content).encode()
    digest = BlobStore(settings.data_dir).write(raw)
    artifact = add_artifact(
        gate, "system_design", content, blob_sha256=digest, sha256=digest, size_bytes=len(raw)
    )
    return project, artifact


def url(diagram, kind="architecture"):
    project, artifact = diagram
    return f"/api/v1/projects/{project}/artifacts/{artifact}/diagrams/{kind}"


def test_render_from_stored_design_with_language_and_isolation(client, app, diagram, monkeypatch, db, engine):
    from aegisflow.diagrams import cycle as diagram_cycle

    image = os.environ.get("YUCREW_DIAGRAM_TEST_IMAGE", "local-diagram:test")
    app.state.settings = app.state.settings.model_copy(update={"diagram_image": image})
    calls = []
    db.close()

    def render(docker, image, candidate, *, deadline, stop):
        assert engine.pool.checkedout() == 0
        calls.append((image, json.loads(candidate)))
        if os.environ.get("YUCREW_DIAGRAM_TEST_IMAGE"):
            return render_box(docker, image, candidate, deadline=deadline, stop=stop)
        return b"<html><body>&lt;b&gt;API&lt;/b&gt;</body></html>"

    monkeypatch.setattr(diagram_cycle, "render", render)
    cycle = diagram_cycle.DiagramCycle(engine, app.state.settings.data_dir, "diagram-test", image=image)
    assert cycle.run(lambda: False)
    assert not cycle.run(lambda: False)
    calls_before_api = len(calls)

    # API chỉ có data chỉ đọc trên bản cài; tuyệt đối không được gọi Docker.
    from aegisflow.runtime.docker import Docker

    def forbidden(*args, **kwargs):
        raise AssertionError("api_must_not_call_docker")

    monkeypatch.setattr(Docker, "run", forbidden)
    monkeypatch.setattr(Docker, "run_capped", forbidden)
    response = client.get(url(diagram), params={"language": "vi"})
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/html")
    assert "sandbox" in response.headers["content-security-policy"]
    assert "connect-src 'none'" in response.headers["content-security-policy"]
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "&lt;b&gt;API&lt;/b&gt;" in response.text
    assert len(calls) == calls_before_api == 2
    assert calls[0][0] == image
    assert {call[1]["meta"]["locale"] for call in calls} == {"en", "vi"}
    assert calls[0][1]["components"][0]["label"] == "<b>API</b>"


@pytest.mark.parametrize(
    "code", ["diagram_timeout", "diagram_too_large", "diagram_failed", "diagram_image_missing"]
)
def test_render_failure_does_not_change_gate(client, app, diagram, monkeypatch, code, engine):
    from aegisflow.diagrams import cycle as diagram_cycle

    app.state.settings = app.state.settings.model_copy(update={"diagram_image": "local-diagram:test"})

    def fail(*args, **kwargs):
        raise DiagramError(code)

    with engine.connect() as conn:
        before = conn.execute(select(tables.gate).where(tables.gate.c.project_id == diagram[0])).all()
    monkeypatch.setattr(diagram_cycle, "render", fail)
    cycle = diagram_cycle.DiagramCycle(
        engine, app.state.settings.data_dir, "diagram-test", image="local-diagram:test"
    )
    assert cycle.run(lambda: False)
    response = client.get(url(diagram))
    assert response.status_code == 409
    assert response.json()["code"] == code
    with engine.connect() as conn:
        assert conn.execute(select(tables.gate).where(tables.gate.c.project_id == diagram[0])).all() == before
    assert client.get(f"/api/v1/projects/{diagram[0]}/artifacts/{diagram[1]}").status_code == 200


def test_diagram_scope_kind_empty_and_configuration(client, diagram, member_project):
    assert client.get(url(diagram)).json()["code"] == "diagram_image_missing"
    assert client.get(url(diagram, "erd")).json()["code"] == "diagram_no_data"
    other = member_project("Other")
    assert client.get(url((other, diagram[1]))).status_code == 404
    assert client.get(url(diagram, "unknown")).status_code == 422
    assert client.get(url(diagram), params={"language": "unknown"}).status_code == 422
    client.cookies.clear()
    assert client.get(url(diagram)).status_code == 401


def test_empty_renderer_setting_is_missing(settings):
    assert settings.model_validate({**settings.model_dump(), "diagram_image": ""}).diagram_image is None


def test_missing_local_image_is_recorded_without_api_docker(client, app, diagram, engine, monkeypatch):
    from aegisflow.diagrams import cycle as diagram_cycle

    app.state.settings = app.state.settings.model_copy(update={"diagram_image": "local-missing:test"})
    calls = []

    def missing(*args, **kwargs):
        calls.append(1)
        raise DiagramError("diagram_image_missing")

    monkeypatch.setattr(diagram_cycle, "render", missing)
    cycle = diagram_cycle.DiagramCycle(
        engine, app.state.settings.data_dir, "diagram-test", image="local-missing:test"
    )
    assert cycle.run(lambda: False)
    assert client.get(url(diagram)).json()["code"] == "diagram_image_missing"
    assert len(calls) == 2
    assert not cycle.run(lambda: False)
    assert cycle.run(lambda: False)
    assert len(calls) == 2


def test_stored_result_cannot_be_reused_for_changed_artifact(
    client, app, diagram, engine, monkeypatch, settings
):
    from aegisflow.diagrams import cycle as diagram_cycle

    app.state.settings = settings.model_copy(update={"diagram_image": "local-diagram:test"})
    monkeypatch.setattr(diagram_cycle, "render", lambda *a, **kw: b"<html>original</html>")
    cycle = diagram_cycle.DiagramCycle(engine, settings.data_dir, "diagram-test", image="local-diagram:test")
    assert cycle.run(lambda: False)
    assert client.get(url(diagram)).status_code == 200
    with engine.begin() as conn:
        row = conn.execute(select(tables.artifact).where(tables.artifact.c.id == diagram[1])).one()
        with BlobStore(settings.data_dir).open(row.blob_sha256) as handle:
            raw = handle.read()
        changed = raw.replace(b"Serve requests", b"Other requests")
        digest = BlobStore(settings.data_dir).write(changed)
        conn.execute(
            tables.artifact.update()
            .where(tables.artifact.c.id == diagram[1])
            .values(blob_sha256=digest, sha256=digest, size_bytes=len(changed))
        )
    assert client.get(url(diagram)).json()["code"] == "diagram_busy"
    assert not cycle.run(lambda: False)
    assert cycle.run(lambda: False)
    assert client.get(url(diagram)).status_code == 200


def test_unavailable_image_setting_is_missing(settings):
    assert (
        settings.model_validate({**settings.model_dump(), "diagram_image": "unavailable"}).diagram_image
        is None
    )


def test_missing_image_still_allows_approval(client, signed_in, diagram, engine, bind_repository):
    import uuid

    from aegisflow.db.engine import etag_of

    bind_repository(diagram[0])
    assert client.get(url(diagram)).json()["code"] == "diagram_image_missing"
    with engine.connect() as conn:
        gate = conn.execute(select(tables.gate).where(tables.gate.c.project_id == diagram[0])).one()
    response = client.post(
        f"/api/v1/projects/{diagram[0]}/requests/{gate.request_id}/approvals",
        headers=signed_in
        | {"If-Match": etag_of(gate.gate_run_id, gate.revision), "Idempotency-Key": uuid.uuid4().hex},
        json={
            "gateRunId": gate.gate_run_id,
            "gate": gate.kind,
            "revision": gate.revision,
            "digest": gate.digest,
            "decision": "approve",
        },
    )
    assert response.status_code == 200, response.text


@pytest.mark.parametrize("tamper", ["source", "html", "language", "external", "symlink"])
def test_api_rejects_tampered_stored_diagram(client, app, diagram, engine, monkeypatch, tamper):
    import hashlib

    from aegisflow.diagrams import cycle as diagram_cycle
    from aegisflow.diagrams.store import result_path

    image = "local-diagram:test"
    app.state.settings = app.state.settings.model_copy(update={"diagram_image": image})
    monkeypatch.setattr(diagram_cycle, "render", lambda *a, **kw: b"<html>original</html>")
    cycle = diagram_cycle.DiagramCycle(engine, app.state.settings.data_dir, "diagram-test", image=image)
    assert cycle.run(lambda: False)
    with engine.connect() as conn:
        digest = conn.scalar(select(tables.artifact.c.blob_sha256).where(tables.artifact.c.id == diagram[1]))
    path = result_path(app.state.settings.data_dir, digest, image, "architecture", "en")
    stored = json.loads(path.read_bytes())
    if tamper == "source":
        stored["source_digest"] = "f" * 64
    elif tamper == "html":
        stored["html"] = "<html>changed</html>"
    elif tamper == "language":
        stored["language"] = "vi"
    elif tamper == "external":
        stored["html"] = '<img src="https://example.invalid/image">'
        stored["html_digest"] = hashlib.sha256(stored["html"].encode()).hexdigest()
    path.unlink()
    if tamper == "symlink":
        target = path.with_suffix(".copy")
        target.write_text(json.dumps(stored))
        path.symlink_to(target)
    else:
        path.write_text(json.dumps(stored))
    response = client.get(url(diagram))
    assert response.status_code == 409
    assert response.json()["code"] == "diagram_failed"


def test_diagram_list_query_explain(engine, diagram):
    from sqlalchemy import text

    from aegisflow.diagrams.cycle import design_page

    with engine.connect() as conn:
        for after in (None, (diagram[0], diagram[1])):
            query = design_page(after).compile(dialect=conn.dialect, compile_kwargs={"literal_binds": True})
            plan = conn.execute(text("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + str(query))).scalar_one()
            assert plan[0]["Plan"]["Node Type"] == "Limit"
            assert plan[0]["Plan"]["Actual Rows"] <= 16
            print(json.dumps({"after": after is not None, "plan": plan[0]}))
