from __future__ import annotations

import json
import shutil
import tempfile
import time
import uuid
from pathlib import Path

import pytest

from aegisflow.design.browser_image import BrowserTools, browser_image
from aegisflow.runtime.docker import Docker
from aegisflow.runtime.sandbox import ensure_image

ROOT = Path(__file__).resolve().parents[3]
SERVER = Path(__file__).with_name("capture_server.py")


@pytest.fixture(scope="session")
def capture_lab():
    install = "capture-" + uuid.uuid4().hex
    docker = Docker(install)
    image = browser_image(
        docker,
        BrowserTools(
            Path("/opt/google/chrome/chrome"),
            Path(shutil.which("node") or "missing"),
            ROOT / "web/node_modules/playwright-core",
            ROOT / "web/node_modules/axe-core/axe.min.js",
            (Path("/usr/share/fonts/truetype/dejavu"), Path("/usr/share/fonts/truetype/liberation")),
        ),
    )
    base = ensure_image(docker)
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="capture-test-") as directory:
        root = Path(directory)
        root.chmod(0o755)
        server = SERVER
        network = (
            docker.run("network", "create", "--internal", *docker.labels(role="capture-network"), install)
            .stdout.decode()
            .strip()
        )
        container = None
        try:
            container = (
                docker.run(
                    "run",
                    "--detach",
                    "--pull",
                    "never",
                    *docker.labels(role="capture-server"),
                    "--network",
                    network,
                    "--network-alias",
                    "server.internal",
                    "--read-only",
                    "--mount",
                    f"type=bind,src={server},dst=/server.py,readonly",
                    "--entrypoint",
                    "python",
                    base,
                    "/server.py",
                )
                .stdout.decode()
                .strip()
            )
            state = docker.run("inspect", "-f", "{{.State.Status}}", container).stdout.decode().strip()
            assert state == "running", state
            yield docker, image, network, root
        finally:
            if container:
                docker.run("rm", "-f", container)
            docker.run("network", "rm", network)


def run_capture(capture_lab, name, cases, *, deadline_ms=60000, step_timeout_ms=1000):
    docker, image, network, root = capture_lab
    job = root / f"{name}-job"
    out = root / f"{name}-out"
    job.mkdir(mode=0o755)
    out.mkdir(mode=0o777)
    out.chmod(0o777)
    (job / "job.json").write_text(
        json.dumps(
            {
                "origin": "http://server.internal:8000",
                "timezone": "UTC",
                "now": "2020-01-01T00:00:00Z",
                "deadline_ms": deadline_ms,
                "step_timeout_ms": step_timeout_ms,
                "cases": cases,
            }
        )
    )
    docker.run(
        "run",
        "--rm",
        "--pull",
        "never",
        *docker.labels(role="capture"),
        "--network",
        network,
        "--read-only",
        "--user",
        "10001:10001",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--tmpfs",
        "/tmp:rw,nosuid,nodev",
        "--mount",
        f"type=bind,src={job},dst=/job,readonly",
        "--mount",
        f"type=bind,src={out},dst=/out",
        "--entrypoint",
        "/usr/local/bin/node",
        image.id,
        "/opt/browser/capture.cjs",
        timeout=90,
    )
    return json.loads((out / "result.json").read_text())


def test_capture_real_page(capture_lab):
    case = {
        "key": "page",
        "path": "/",
        "expect_path": "/",
        "width": 400,
        "height": 300,
        "locale": "en-US",
        "theme": "light",
        "ready": {"test_id": "ready"},
        "steps": [],
    }
    cases = [
        case,
        {**case, "key": "redirect", "path": "/login-redirect"},
        {
            **case,
            "key": "error",
            "path": "/error",
            "expect_path": "/error",
            "steps": [{"type": "expect_hidden", "target": {"test_id": "ready"}}],
        },
    ]
    first = run_capture(capture_lab, "real", cases)
    second = run_capture(capture_lab, "real-again", cases)
    assert first[0]["status"] == "ok", (
        first[0]["status"],
        first[0]["http_status"],
        first[0]["ready"],
        first[0].get("phase"),
        first[0]["request_errors"],
        second[0]["status"],
    )
    assert first[0]["screenshot"]["sha256"] == second[0]["screenshot"]["sha256"]
    assert "diagnostic message" in first[0]["console_errors"]
    assert first[1]["status"] == "path_mismatch" and first[1]["final_path"] == "/login"
    assert any(
        error == {"code": "outside_origin", "method": "GET", "path": "/probe"}
        for error in first[0]["request_errors"]
    )
    assert first[2]["http_status"] == 500
    assert any(text.startswith("Failed to load resource:") for text in first[2]["console_errors"])
    assert first[2]["status"] == "step_failed"
    assert first[2]["axe"]


def _case(key, path, **extra):
    return {
        "key": key,
        "path": path,
        "expect_path": path,
        "width": 400,
        "height": 300,
        "locale": "en-US",
        "theme": "light",
        "ready": {"test_id": "ready"},
        "steps": [],
        **extra,
    }


def test_capture_network_json_status_and_error(capture_lab):
    cases = [
        _case(
            "json-ok",
            "/json",
            network=[{"method": "GET", "path": "/answer", "status": 200, "json": {"answer": "Answer text"}}],
            steps=[{"type": "expect_text", "target": {"test_id": "ready"}, "value": "Answer text"}],
        ),
        _case(
            "json-error",
            "/json",
            network=[
                {"method": "GET", "path": "/answer", "status": 503, "json": {"error": "Service unavailable"}}
            ],
            steps=[{"type": "expect_text", "target": {"test_id": "ready"}, "value": "Service unavailable"}],
        ),
    ]
    results = run_capture(capture_lab, "json", cases)
    assert results[0]["status"] == "ok" and results[0]["ready"]
    assert results[1]["status"] == "ok" and results[1]["ready"]
    assert "diagnostic message" in results[1]["console_errors"]
    assert not any("503" in text for text in results[1]["console_errors"])


def test_capture_abort_reports_offline_and_request(capture_lab):
    result = run_capture(
        capture_lab,
        "abort",
        [
            _case(
                "abort",
                "/abort",
                network=[{"method": "GET", "path": "/offline", "abort": True}],
                steps=[{"type": "expect_text", "target": {"test_id": "ready"}, "value": "Offline"}],
            )
        ],
    )[0]
    assert result["status"] == "ok"
    assert any(error["path"] == "/offline" for error in result["request_errors"])


def test_capture_hang_keeps_loading(capture_lab):
    result = run_capture(
        capture_lab,
        "hang",
        [
            _case(
                "hang",
                "/hang",
                network=[{"method": "GET", "path": "/slow", "hang": True}],
                steps=[{"type": "expect_text", "target": {"test_id": "ready"}, "value": "Loading"}],
            )
        ],
    )[0]
    assert result["status"] == "ok" and result["ready"]


def test_capture_unstable_animation_keeps_screenshot(capture_lab):
    result = run_capture(capture_lab, "unstable", [_case("unstable", "/unstable")])[0]
    assert result["status"] == "capture_unstable" and result["unstable"]
    assert result["screenshot"] is not None


def test_capture_random_and_date_are_reproducible(capture_lab):
    case = _case(
        "random",
        "/random",
        steps=[
            {"type": "expect_text", "target": {"test_id": "date"}, "value": "2020-01-01"},
            {"type": "expect_text", "target": {"test_id": "kind"}, "value": "number"},
        ],
    )
    first = run_capture(capture_lab, "random", [case])[0]
    second = run_capture(capture_lab, "random-again", [case])[0]
    assert first["status"] == second["status"] == "ok"
    assert first["screenshot"]["sha256"] == second["screenshot"]["sha256"]
    assert first["steps"] == [{"index": 0, "ok": True}, {"index": 1, "ok": True}]


def test_capture_timeout_does_not_block_next_case(capture_lab):
    results = run_capture(
        capture_lab, "timeout", [_case("never", "/never"), _case("after", "/")], deadline_ms=3000
    )
    assert results[0]["status"] == "timeout"
    assert results[1]["status"] == "ok"


def test_capture_timeout_after_the_screenshot_leaves_no_stray_image(capture_lab):
    slow = _case("slow", "/")
    slow["steps"] = [{"type": "click", "target": {"test_id": "missing"}}]
    results = run_capture(
        capture_lab, "late", [slow, _case("after", "/")], deadline_ms=9000, step_timeout_ms=15000
    )
    assert [r["status"] for r in results] == ["timeout", "ok"]
    out = capture_lab[3] / "late-out"
    assert {p.name for p in out.iterdir()} == {"result.json", "1.png"}


def test_capture_form_steps_and_missing_click_are_bounded(capture_lab):
    form = _case(
        "form",
        "/form",
        ready={"label": "Name"},
        steps=[
            {"type": "click", "target": {"role": "button", "name": "Save"}},
            {"type": "fill", "target": {"label": "Name"}, "value": "Ada"},
            {"type": "press", "target": {"label": "Name"}, "value": "Enter"},
            {"type": "expect_path", "path": "/submitted"},
            {"type": "expect_text", "target": {"test_id": "submitted"}, "value": "Submitted"},
            {"type": "expect_visible", "target": {"test_id": "submitted"}},
        ],
    )
    missing = _case(
        "missing",
        "/",
        steps=[
            {"type": "click", "target": {"test_id": "missing"}},
            {"type": "expect_visible", "target": {"test_id": "ready"}},
            {"type": "expect_path", "path": "/"},
        ],
    )
    started = time.monotonic()
    results = run_capture(capture_lab, "form", [form, missing])
    elapsed = time.monotonic() - started
    assert results[0]["status"] == "ok"
    assert all(step["ok"] for step in results[0]["steps"])
    assert results[1]["status"] == "step_failed"
    assert results[1]["steps"] == [
        {"index": 0, "ok": False},
        {"index": 1, "ok": True},
        {"index": 2, "ok": True},
    ]
    # Bước hỏng dừng ở hạn riêng của nó, không chờ hết 60 giây của job; phần còn lại là khởi động Chrome.
    assert elapsed < 20


def test_capture_container_isolation(capture_lab, monkeypatch):
    docker, image, network, root = capture_lab
    job = root / "isolated-job"
    job.mkdir(mode=0o755)
    marker = "YUCREW_TEST_WORKER_MARKER"
    monkeypatch.setenv(marker, "present")
    script = """
const fs = require('fs');
const net = require('net');
let denied = false;
try { fs.writeFileSync('/job/probe', 'x'); } catch (_) { denied = true; }
const socket = net.connect({host: '192.0.2.1', port: 80});
socket.setTimeout(1000);
socket.on('connect', () => {
 console.log(JSON.stringify([denied, !process.env.YUCREW_TEST_WORKER_MARKER, false]));
 socket.destroy(); });
const blocked = () => {
 console.log(JSON.stringify([denied, !process.env.YUCREW_TEST_WORKER_MARKER, true]));
 socket.destroy(); };
socket.on('error', blocked); socket.on('timeout', blocked);
"""
    result = docker.run(
        "run",
        "--rm",
        "--pull",
        "never",
        *docker.labels(role="capture-isolation"),
        "--network",
        network,
        "--read-only",
        "--user",
        "10001:10001",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--tmpfs",
        "/tmp:rw,nosuid,nodev",
        "--mount",
        f"type=bind,src={job},dst=/job,readonly",
        "--entrypoint",
        "/usr/local/bin/node",
        image.id,
        "-e",
        script,
        timeout=10,
    )
    assert json.loads(result.stdout) == [True, True, True]
