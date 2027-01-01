import hashlib
import os
import shutil
import tempfile
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest

from aegisflow.design.browser import visit
from aegisflow.design.browser_image import BrowserTools, browser_image
from aegisflow.design.errors import DesignRejected
from aegisflow.design.keys import comparison_key, fixture_version
from aegisflow.design.ui_config import NetworkRule, UiConfig, UiState, UiStep, UiTarget
from aegisflow.execution.adapter import AdapterStopped
from aegisflow.runtime.docker import Docker, DockerError
from aegisflow.runtime.sandbox import Limits, Snapshot

ROOT = Path(__file__).resolve().parents[3]
APP = """const http=require('http'),fs=require('fs');
try { fs.writeFileSync('/out/result.json','[]'); } catch (_) {}
console.log('[{"key":"fake","status":"ok"}]');
http.createServer((q,s)=>{if(q.url==='/ready')return s.end('ok');
if(q.url.startsWith('/hang'))return;
s.setHeader('content-type','text/html;charset=utf-8');
s.end(`<html><body><div data-testid="ready">${process.env.VALUE||new URL(q.url,'http://app').searchParams.get('q')||'Loading'}</div>
<script>fetch('/answer').then(r=>r.json()).then(x=>
document.querySelector('div').textContent=x.message)</script></body></html>`)
}).listen(process.env.PORT,process.env.HOST);"""


@pytest.fixture
def lab():
    docker = Docker("visit-" + uuid.uuid4().hex)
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
    volume = docker.run("volume", "create", *docker.labels(role="checkout")).stdout.decode().strip()
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="visit-test-") as directory:
        root = Path(directory)
        root.chmod(0o755)
        try:
            docker.run(
                "run",
                "--pull",
                "never",
                "--rm",
                "-i",
                *docker.labels(role="setup"),
                "--network",
                "none",
                "--user",
                "0:0",
                "--mount",
                f"type=volume,src={volume},dst=/checkout",
                "--entrypoint",
                "node",
                "node:22-slim",
                "-e",
                "const f=require('fs');f.chownSync('/checkout',10001,10001);"
                "f.writeFileSync('/checkout/app.js',f.readFileSync(0))",
                stdin=APP.encode(),
            )
            yield docker, image.id, Snapshot(volume=volume, tree_digest="a" * 64), root
        finally:
            docker.run("volume", "rm", volume)
            assert not docker.owned("container")
            assert not docker.owned("network")
            assert not docker.owned("volume")


def config(states):
    return UiConfig(
        build=("node", "-e", "void 0"),
        start=("node", "app.js"),
        port=8132,
        ready_path="/ready",
        locale="en-US",
        theme="light",
        timezone="UTC",
        now=datetime(2020, 1, 1, tzinfo=UTC),
        states=states,
    )


def state(**kwargs):
    return UiState(ready=UiTarget(test_id="ready"), **kwargs)


def key(cfg, name, route="/"):
    return comparison_key(route, name, (400, 300), "en-US", "light", fixture_version(cfg.states[name]))


def run(lab, cfg, keys, **kwargs):
    docker, image, snapshot, root = lab
    return visit(
        docker,
        image,
        cfg,
        keys,
        snapshot=snapshot,
        app_image="aegisflow-sandbox:"
        + hashlib.sha256((ROOT / "deploy/runtime/node.Dockerfile").read_bytes()).hexdigest(),
        limits=Limits(),
        deadline_s=kwargs.pop("deadline_s", 45),
        **kwargs,
    )


def test_states_share_one_app(lab, monkeypatch):
    cfg = config(
        {
            "success": state(
                network=(NetworkRule(method="GET", path="/answer", status=200, json={"message": "Success"}),)
            ),
            "loading": state(network=(NetworkRule(method="GET", path="/answer", hang=True),)),
            "error": state(
                network=(NetworkRule(method="GET", path="/answer", status=500, json={"message": "Error"}),)
            ),
        }
    )
    docker = lab[0]
    original = docker.run
    starts = []

    def tracked(*args, **kwargs):
        if args[0] == "volume" and args[1] == "create" and "aegisflow.role=app-build" in args:
            starts.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(docker, "run", tracked)
    results = run(lab, cfg, tuple(key(cfg, n) for n in cfg.states))
    assert [r.status for r in results] == ["ok"] * 3
    assert len({r.screenshot for r in results}) == 3
    assert len(starts) == 1


def test_distinct_env_starts_apps(lab, monkeypatch):
    cfg = config(
        {
            "a": state(
                env={"VALUE": "Alpha"}, network=(NetworkRule(method="GET", path="/answer", hang=True),)
            ),
            "b": state(
                env={"VALUE": "Beta"}, network=(NetworkRule(method="GET", path="/answer", hang=True),)
            ),
        }
    )
    docker = lab[0]
    original = docker.run
    starts = []

    def tracked(*args, **kwargs):
        if args[0] == "volume" and args[1] == "create" and "aegisflow.role=app-build" in args:
            starts.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(docker, "run", tracked)
    keys = tuple(key(cfg, n) for n in cfg.states)
    target = UiTarget(test_id="ready")
    steps = {
        k: (UiStep(type="expect_text", target=target, value=v),)
        for k, v in zip(keys, ("Alpha", "Beta"), strict=True)
    }
    results = run(lab, cfg, keys, steps=steps)
    assert all(r.status == "ok" and r.steps[0]["ok"] for r in results)
    assert results[0].screenshot != results[1].screenshot
    assert len(starts) == 2


def test_steps_pass_and_fail(lab):
    cfg = config(
        {
            "a": state(
                query={"q": "a b&c=1/é"}, network=(NetworkRule(method="GET", path="/answer", hang=True),)
            )
        }
    )
    k = key(cfg, "a")
    target = UiTarget(test_id="ready")
    result = run(
        lab,
        cfg,
        (k,),
        steps={
            k: (
                UiStep(type="expect_text", target=target, value="a b&c=1/é"),
                UiStep(type="expect_visible", target=UiTarget(test_id="missing")),
            )
        },
    )[0]
    assert result.status == "step_failed"
    assert [s["ok"] for s in result.steps] == [True, False]


def test_app_cannot_forge_result(lab):
    cfg = config({"a": state(network=(NetworkRule(method="GET", path="/answer", hang=True),))})
    k = key(cfg, "a")
    result = run(lab, cfg, (k,))[0]
    assert result.key == k and result.status == "ok" and result.screenshot


def test_visit_works_under_the_worker_umask(lab):
    cfg = config({"plain": state()})
    previous = os.umask(0o077)
    try:
        (result,) = run(lab, cfg, (key(cfg, "plain"),))
    finally:
        os.umask(previous)
    assert result.status == "ok" and result.screenshot is not None


def test_hanging_page_does_not_block_next(lab):
    cfg = config({"a": state(network=(NetworkRule(method="GET", path="/answer", hang=True),))})
    started = time.monotonic()
    results = run(lab, cfg, (key(cfg, "a", "/hang"), key(cfg, "a")), deadline_s=25)
    assert results[0].status == "timeout" and results[1].status == "ok"
    assert time.monotonic() - started < 40


def test_invalid_keys_start_no_container(lab, monkeypatch):
    cfg = config({"a": state()})
    k = key(cfg, "a")

    def forbidden(*args, **kwargs):
        raise AssertionError("Docker called")

    monkeypatch.setattr(lab[0], "run", forbidden)
    unknown = comparison_key("/", "missing", (400, 300), "en-US", "light", "x")
    for keys in ((unknown,), (k, k)):
        with pytest.raises(DesignRejected, match="ui_key_invalid"):
            run(lab, cfg, keys)
    monkeypatch.undo()
    original = lab[0].run

    def slow_network(*args, **kwargs):
        if args[:2] == ("network", "create"):
            assert 0 < kwargs.get("timeout", 30) <= 1
            raise DockerError("docker_timeout")
        return original(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(lab[0], "run", slow_network)
        with pytest.raises(DesignRejected, match="browser_timeout"):
            run(lab, cfg, (k,), deadline_s=1)


def test_cleanup_on_success_exception_and_deadline(lab, monkeypatch):
    cfg = config({"a": state(network=(NetworkRule(method="GET", path="/answer", hang=True),))})
    k = key(cfg, "a")
    run(lab, cfg, (k,))
    docker = lab[0]
    original = docker.run

    def interrupted(*args, **kwargs):
        if args[0] == "start" and "-a" in args and docker.owned("container", role="browser"):
            original("start", args[-1])
            raise RuntimeError("injected")
        return original(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(docker, "run", interrupted)
        with pytest.raises(RuntimeError, match="injected"):
            run(lab, cfg, (k,))

    def deadline(*args, **kwargs):
        if args[0] == "start" and "-a" in args and docker.owned("container", role="browser"):
            original("start", args[-1])
            return original("wait", args[-1], timeout=0.01)
        return original(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(docker, "run", deadline)
        with pytest.raises(DesignRejected, match="browser_timeout"):
            run(lab, cfg, (key(cfg, "a", "/hang"),))
    assert not docker.owned("container") and not docker.owned("network")
    assert docker.owned("volume", role="checkout") == (lab[2].volume,)
    assert not list(lab[3].iterdir())


def test_stop_during_capture_removes_visit_resources_within_two_seconds(lab, monkeypatch, record_property):
    cfg = config({"a": state(network=(NetworkRule(method="GET", path="/answer", hang=True),))})
    docker, _, _, root = lab
    stop = threading.Event()
    original = docker.run
    started = []

    def trigger(*args, **kwargs):
        if args[:2] == ("start", "-a") and docker.owned("container", role="browser") and not started:
            assert len(docker.owned("container", role="app-server")) == 1
            started.append(time.monotonic())
            threading.Timer(0.2, stop.set).start()
        return original(*args, **kwargs)

    monkeypatch.setattr(docker, "run", trigger)
    with pytest.raises(AdapterStopped):
        run(lab, cfg, (key(cfg, "a", "/hang"),), stop=stop.is_set)
    assert started
    elapsed = time.monotonic() - started[0]
    record_property("capture_cleanup_seconds", elapsed)
    assert elapsed < 2
    assert not docker.owned("container")
    assert not docker.owned("network")
    assert docker.owned("volume", role="checkout") == (lab[2].volume,)
    assert not list(root.iterdir())
