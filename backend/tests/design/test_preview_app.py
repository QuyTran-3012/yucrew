import json
import secrets
import tempfile
from pathlib import Path
from uuid import uuid4

from sqlalchemy import func, insert, select, update
from starlette.testclient import TestClient

from aegisflow.api.blobs import BlobStore
from aegisflow.api.sessions import COOKIE
from aegisflow.db import tables as t
from aegisflow.delivery.git import diff_trees, run_git
from aegisflow.design.preview_server import Builder, PreviewServer
from aegisflow.design.prototype import prototype_commit
from aegisflow.design.ui_config import UiConfig
from aegisflow.runtime.preview import PREVIEW_COOKIE, preview_app
from tests.api.conftest import *  # noqa: F401,F403
from tests.api.test_previews import preview_gate as _preview_gate
from tests.api.test_previews import url
from tests.design.test_qa_app import APP

preview_gate = _preview_gate

ROOT = Path(__file__).resolve().parents[3]


def test_real_preview_gateway_cookie_egress_and_decision_cleanup(
    engine,
    preview_gate,
    settings,
    app,
    client,
    signed_in,
    monkeypatch,
    owner,
):
    from aegisflow.api import previews
    from aegisflow.design import origins

    gate = preview_gate
    install = "preview-test-" + uuid4().hex
    with tempfile.TemporaryDirectory(dir=ROOT, prefix=".preview-test-") as directory:
        data = Path(directory)
        run_settings = settings.model_copy(
            update={"data_dir": data, "preview_install_id": install, "execution": "claude"}
        )
        app.state.settings = run_settings
        clone = data / "clones/repo"
        clone.mkdir(parents=True)
        run_git(clone, "init", "-q")
        probe = """if(q.url==='/cookie'){s.end(q.headers.cookie||'none');return;}
if(q.url==='/egress'){
const c=require('net').connect({host:'198.51.100.1',port:443});
c.setTimeout(500);c.on('connect',()=>{s.end('escaped');c.destroy()});
c.on('timeout',()=>{s.end('timeout');c.destroy()});
c.on('error',e=>s.end(e.code));return;}
"""
        source = (
            APP.replace("s.end(", probe + "s.end(", 1).replace("COLOR", "black").replace("SCRIPT", "void 0")
        )
        (clone / "app.js").write_text(source)
        run_git(clone, "add", ".")
        run_git(clone, "-c", "user.name=Test", "-c", "user.email=test@localhost", "commit", "-qm", "base")
        base = run_git(clone, "rev-parse", "HEAD").decode().strip()
        (clone / "app.js").write_text(source + "\n// preview snapshot\n")
        run_git(clone, "add", ".")
        tree = run_git(clone, "write-tree").decode().strip()
        patch = diff_trees(clone, base, tree)
        store = BlobStore(data)
        digest = store.write(patch)
        with engine.begin() as conn:
            prototype = conn.execute(select(t.artifact).where(t.artifact.c.kind == "prototype")).one()
            patch_row = dict(prototype._mapping) | {
                "id": uuid4().hex,
                "kind": "patch",
                "content": None,
                "base_sha": base,
                "sha256": digest,
                "blob_sha256": digest,
                "size_bytes": len(patch),
            }
            conn.execute(insert(t.artifact).values(patch_row))
            sha, _ = prototype_commit(
                clone, base, patch, request_id=gate.request_id, at=patch_row["created_at"]
            )
            conn.execute(
                update(t.artifact)
                .where(t.artifact.c.id == prototype.id)
                .values(content={"mode": "static_html", "patch_sha256": digest})
            )
            conn.execute(
                update(t.artifact)
                .where(t.artifact.c.kind == "design_check")
                .values(base_sha=base, head_sha=sha)
            )
        config = UiConfig.model_validate(
            {
                "build": ["node", "-e", "void 0"],
                "start": ["node", "app.js"],
                "port": 8138,
                "ready_path": "/ready",
                "locale": "en-US",
                "theme": "light",
                "timezone": "UTC",
                "now": "2020-01-01T00:00:00Z",
                "states": {},
            }
        )
        monkeypatch.setattr(previews, "load_ui", lambda *args: config)
        monkeypatch.setattr(origins, "load_ui", lambda *args: config)
        builder = Builder(engine, run_settings)
        failures = []

        def build(row):
            import traceback

            try:
                return builder(row)
            except Exception as error:
                failures.append(
                    (
                        type(error).__name__,
                        tuple(
                            (frame.name, frame.lineno) for frame in traceback.extract_tb(error.__traceback__)
                        ),
                    )
                )
                raise

        server = PreviewServer(engine, install, build=build, cleanup=builder.cleanup)
        try:
            server.start()
            opened = client.post(url(gate), headers=signed_in | {"Idempotency-Key": uuid4().hex})
            assert opened.status_code == 200
            grant = opened.json()["value"]
            server.tick()
            assert not failures, failures
            with engine.connect() as conn:
                row = conn.execute(select(t.preview)).one()
                assert (row.status, row.reason) == ("ready", None)
            with TestClient(preview_app(server.previews), base_url=grant["origin"]) as gateway:
                first = gateway.get(
                    "/__aegisflow/open", params={"token": grant["token"]}, follow_redirects=False
                )
                assert first.status_code == 303
                assert gateway.get("/__aegisflow/open", params={"token": grant["token"]}).status_code == 403
                page = gateway.get("/")
                assert page.status_code == 200 and "<h1" in page.text and "Ready" in page.text
                console_value = secrets.token_urlsafe(24)
                cookies = f"{COOKIE}={console_value}; {PREVIEW_COOKIE}={gateway.cookies.get(PREVIEW_COOKIE)}"
                cookie_seen = gateway.get("/cookie", headers={"Cookie": cookies})
                assert cookie_seen.status_code == 200
                assert console_value not in cookie_seen.text and cookie_seen.text == "none"
                assert gateway.get("/egress").text in ("ENETUNREACH", "EHOSTUNREACH")
                containers = builder.docker.owned("container", role="app-server")
                inspections = [
                    json.loads(builder.docker.run("inspect", item).stdout)[0] for item in containers
                ]
                assert inspections and all(item["HostConfig"]["ReadonlyRootfs"] for item in inspections)
                networks = builder.docker.owned("network")
                assert len(networks) == 1
                network = json.loads(builder.docker.run("network", "inspect", networks[0]).stdout)[0]
                assert network["Internal"]
                with engine.begin() as conn:
                    conn.execute(
                        insert(t.approval).values(
                            project_id=gate.project_id,
                            id=uuid4().hex,
                            request_id=gate.request_id,
                            gate_run_id=gate.gate_run_id,
                            gate="design",
                            target_id=gate.request_id,
                            revision=1,
                            digest=gate.digest,
                            actor_id=owner,
                            decision="approved",
                            decided_at=func.now(),
                        )
                    )
                assert gateway.get("/").status_code == 403
                server.tick()
                server.tick()
                assert gateway.get("/").status_code == 403
            assert builder.docker.owned("container") == ()
            assert builder.docker.owned("network") == ()
            assert builder.docker.owned("volume") == ()
        finally:
            server.stop()
