import os
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from aegisflow.design.browser_image import BrowserTools, browser_image
from aegisflow.design.checks import run_design_check
from aegisflow.design.keys import comparison_key, fixture_version
from aegisflow.design.ui_config import UiConfig, UiState, UiTarget
from aegisflow.execution.adapter import AdapterStopped
from aegisflow.runtime.docker import Docker
from aegisflow.runtime.sandbox import ensure_image

ROOT = Path(__file__).resolve().parents[3]
GOOD_APP = """
const h = require('http');
h.createServer((q, s) => {
  if (q.url.startsWith('/hang')) return;
  s.setHeader('content-type', 'text/html');
  s.end(q.url === '/ready' ? 'ok' :
    '<html lang="en"><head><title>App</title></head>' +
    '<body><main><h1>App</h1><p data-testid="ready">Ready</p></main></body></html>');
}).listen(process.env.PORT, process.env.HOST);
"""
BAD_APP = "process.exit(1)"


@pytest.fixture
def lab(tmp_path, monkeypatch):
    docker = Docker("checks-app-" + uuid.uuid4().hex)
    node = ensure_image(docker, "node.Dockerfile")
    browser = browser_image(
        docker,
        BrowserTools(
            Path("/opt/google/chrome/chrome"),
            Path(shutil.which("node") or "missing"),
            ROOT / "web/node_modules/playwright-core",
            ROOT / "web/node_modules/axe-core/axe.min.js",
            (Path("/usr/share/fonts/truetype/dejavu"), Path("/usr/share/fonts/truetype/liberation")),
        ),
    )
    volumes = {}
    for name, source in (("base", GOOD_APP), ("head", GOOD_APP)):
        volume = (
            docker.run("volume", "create", *docker.labels(role="snapshot", revision=name))
            .stdout.decode()
            .strip()
        )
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
            node,
            "-e",
            "const f=require('fs');f.chownSync('/checkout',10001,10001);"
            "f.writeFileSync('/checkout/app.js',f.readFileSync(0))",
            stdin=source.encode(),
        )
        volumes[name] = volume
    temp_root = tmp_path / "visit-temp"
    temp_root.mkdir()
    monkeypatch.setenv("TMPDIR", str(temp_root))
    try:
        yield docker, node, browser, volumes, temp_root, tmp_path
    finally:
        for volume in volumes.values():
            docker.run("volume", "rm", volume)
        assert not docker.owned("container")
        assert not docker.owned("network")
        assert not docker.owned("volume")


def exercise(lab, clone, *, broken_head=False, route="/", stop=lambda: False):
    docker, node, browser, volumes, _, _ = lab
    if broken_head:
        docker.run(
            "run",
            "--pull",
            "never",
            "--rm",
            *docker.labels(role="setup"),
            "--network",
            "none",
            "--user",
            "0:0",
            "--mount",
            f"type=volume,src={volumes['head']},dst=/checkout",
            "--entrypoint",
            "node",
            node,
            "-e",
            "require('fs').writeFileSync('/checkout/app.js',process.argv[1])",
            BAD_APP,
        )
    cfg = UiConfig(
        build=("node", "-e", "void 0"),
        start=("node", "app.js"),
        port=8132,
        ready_path="/ready",
        locale="en-US",
        theme="light",
        timezone="UTC",
        now=datetime(2020, 1, 1, tzinfo=UTC),
        states={"success": UiState(ready=UiTarget(test_id="ready"))},
    )
    key = comparison_key(
        route, "success", (400, 300), "en-US", "light", fixture_version(cfg.states["success"])
    )
    bundle = SimpleNamespace(mode="design", keys=(key,), missing=(key,))
    snapshots = []

    def snapshot(_docker, _clone, sha, _grant, *, deadline_s):
        snapshots.append(sha)
        source = volumes["base" if sha == "base" else "head"]
        volume = (
            docker.run("volume", "create", *docker.labels(role="run-snapshot", revision=sha))
            .stdout.decode()
            .strip()
        )
        docker.run(
            "run",
            "--pull",
            "never",
            "--rm",
            *docker.labels(role="snapshot-copy"),
            "--network",
            "none",
            "--user",
            "0:0",
            "--mount",
            f"type=volume,src={source},dst=/source,readonly",
            "--mount",
            f"type=volume,src={volume},dst=/target",
            "--entrypoint",
            "node",
            node,
            "-e",
            "const f=require('fs');f.cpSync('/source','/target',{recursive:true});"
            "f.chownSync('/target',10001,10001)",
        )
        temporary = tempfile.TemporaryDirectory(prefix="snapshot-")
        return SimpleNamespace(volume=volume, tree_digest="a" * 64), temporary

    def remove_snapshot(item):
        docker.run("volume", "rm", item.volume)

    def packer(_images):
        return b"archive"

    result = run_design_check(
        docker=docker,
        clone=clone,
        base_sha="base",
        commit_sha="head",
        patch=b"patch",
        prototype=SimpleNamespace(mode="patch", preview_only_files=(), snapshot_id="model-snapshot"),
        plan=object(),
        pack=SimpleNamespace(design_system=SimpleNamespace(tokens=(), token_sources=())),
        workflow="feature",
        config=cfg,
        tools=object(),
        install=lambda *a, **k: None,
        grant=object(),
        stop=stop,
        image=lambda *_: browser,
        snapshot=snapshot,
        remove_snapshot=remove_snapshot,
        inspect_prototype=lambda *a: (),
        prepare=lambda *a, **k: bundle,
        packer=packer,
    )
    return result, snapshots


def clone_repo(path):
    path.mkdir()
    (path / "seed.txt").write_text("seed")
    env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    for args in (
        ("init", "-q"),
        ("-c", "user.name=test", "-c", "user.email=test@invalid", "add", "seed.txt"),
        ("-c", "user.name=test", "-c", "user.email=test@invalid", "commit", "-qm", "seed"),
    ):
        subprocess.run(("git", *args), cwd=path, env=env, check=True, capture_output=True)


def assert_clone_untouched(clone):
    env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    status = subprocess.run(
        ("git", "status", "--porcelain"), cwd=clone, env=env, check=True, capture_output=True, text=True
    )
    assert status.stdout == ""
    assert sorted(p.name for p in clone.iterdir() if p.name != ".git") == ["seed.txt"]


def test_patch_app_passes_and_leaves_no_visit_resources(lab):
    clone = lab[5] / "clone-pass"
    clone_repo(clone)
    result, snapshots = exercise(lab, clone)
    assert result.check is not None and result.check.passed
    assert snapshots == ["head"]
    assert_clone_untouched(clone)
    assert not lab[0].owned("container") and not lab[0].owned("network")
    assert set(lab[0].owned("volume")) == set(lab[3].values())
    assert not list(lab[4].iterdir())


def test_broken_patch_fails_after_trying_base_and_cleans_everything(lab):
    clone = lab[5] / "clone-fail"
    clone_repo(clone)
    result, snapshots = exercise(lab, clone, broken_head=True)
    assert result.check is not None and not result.check.passed
    assert snapshots == ["head", "base"]
    assert_clone_untouched(clone)
    assert not lab[0].owned("container") and not lab[0].owned("network")
    assert set(lab[0].owned("volume")) == set(lab[3].values())
    assert not list(lab[4].iterdir())


def test_stop_during_capture_cleans_everything_within_two_seconds(lab, monkeypatch, record_property):
    clone = lab[5] / "clone-stop"
    clone_repo(clone)
    stopped = threading.Event()
    original = lab[0].run
    started = []

    def trigger(*args, **kwargs):
        if args[:2] == ("start", "-a") and lab[0].owned("container", role="browser") and not started:
            assert len(lab[0].owned("container", role="app-server")) == 1
            started.append(time.monotonic())
            timer = threading.Timer(0.2, stopped.set)
            timer.start()
        return original(*args, **kwargs)

    monkeypatch.setattr(lab[0], "run", trigger)
    with pytest.raises(AdapterStopped):
        exercise(lab, clone, route="/hang", stop=stopped.is_set)
    assert started
    elapsed = time.monotonic() - started[0]
    record_property("capture_cleanup_seconds", elapsed)
    assert elapsed < 2
    assert_clone_untouched(clone)
    assert not lab[0].owned("container") and not lab[0].owned("network")
    assert set(lab[0].owned("volume")) == set(lab[3].values())
    assert not list(lab[4].iterdir())
