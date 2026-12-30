import hashlib
import shutil
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from aegisflow.design.base_capture import run_base_capture
from aegisflow.design.baselines import Baseline
from aegisflow.design.browser import visit
from aegisflow.design.browser_image import BrowserTools, browser_image
from aegisflow.design.keys import comparison_key, fixture_version
from aegisflow.design.qa_stage import run_browser_qa
from aegisflow.design.ui_config import UiConfig, UiState, UiTarget, Viewport
from aegisflow.runtime.docker import Docker
from aegisflow.runtime.sandbox import Snapshot, ensure_image

ROOT = Path(__file__).resolve().parents[3]
APP = (
    "const h=require('http');h.createServer((q,s)=>{s.setHeader('content-type','text/html');"
    "s.end(q.url==='/ready'?'ok':'<html lang=\"en\"><head><title>Fixture</title></head>"
    '<body><main><h1 style="color:COLOR" data-testid="ready">Ready</h1><p>Ready</p>'
    "</main></body></html>')}).listen(process.env.PORT,process.env.HOST);"
)


@pytest.mark.skipif(shutil.which("docker") is None, reason="Docker CLI unavailable")
def test_base_capture_is_exact_for_refactor_and_detects_one_colour_unit(tmp_path):
    install_id = "base-capture-" + uuid.uuid4().hex
    docker = Docker(install_id)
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
    volumes = []
    try:
        for name, colour in (
            ("base", "rgb(10, 10, 10)"),
            ("same", "rgb(10, 10, 10)"),
            ("one-unit", "rgb(11, 10, 10)"),
            ("counter", "rgb(10, 10, 10)"),
        ):
            volume = (
                docker.run("volume", "create", *docker.labels(role="base-capture-fixture", revision=name))
                .stdout.decode()
                .strip()
            )
            volumes.append(volume)
            docker.run(
                "run",
                "--pull",
                "never",
                "--rm",
                "-i",
                *docker.labels(role="base-capture-setup"),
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
                "f.writeFileSync('/checkout/app.js',process.argv[1])",
                (
                    APP.replace("COLOR", colour)
                    if name != "counter"
                    else APP.replace(
                        "<p>Ready</p>",
                        "<p>' + require('crypto').randomBytes(16).toString('hex') + '</p>",
                    ).replace("COLOR", colour)
                ),
                timeout=30,
            )
        config = UiConfig(
            build=("node", "-e", "void 0"),
            start=("node", "app.js"),
            port=8138,
            ready_path="/ready",
            locale="en-US",
            theme="light",
            timezone="UTC",
            now=datetime(2020, 1, 1, tzinfo=UTC),
            viewports=(Viewport(width=400, height=300),),
            states={"success": UiState(ready=UiTarget(test_id="ready"))},
        )
        key = comparison_key(
            "/", "success", (400, 300), "en-US", "light", fixture_version(config.states["success"])
        )
        plan = SimpleNamespace(
            tasks=(SimpleNamespace(key="T1", ui=SimpleNamespace(routes=("/",), states=("success",))),)
        )
        pack = SimpleNamespace(design_system=SimpleNamespace(tokens=()))

        def snapshot(_docker, _clone, sha, _grant, *, deadline_s):
            return Snapshot(
                volume=volumes[
                    0 if sha == "base" else (1 if sha == "same" else (3 if sha == "counter" else 2))
                ],
                tree_digest="a" * 64,
            ), SimpleNamespace(cleanup=lambda: None)

        baseline = run_base_capture(
            docker=docker,
            clone=tmp_path,
            base_sha="base",
            plan=plan,
            pack=pack,
            config=config,
            tools=BrowserTools(
                Path("/opt/google/chrome/chrome"),
                Path(shutil.which("node") or "missing"),
                ROOT / "web/node_modules/playwright-core",
                ROOT / "web/node_modules/axe-core/axe.min.js",
                (Path("/usr/share/fonts/truetype/dejavu"), Path("/usr/share/fonts/truetype/liberation")),
            ),
            install=lambda *args, **kwargs: None,
            grant=object(),
            stop=lambda: False,
            snapshot=snapshot,
            remove_snapshot=lambda _item: None,
            visit=visit,
        )
        assert baseline.error_kind is None and baseline.environment is not None
        unstable = run_base_capture(
            docker=docker,
            clone=tmp_path,
            base_sha="counter",
            plan=plan,
            pack=pack,
            config=config,
            tools=BrowserTools(
                Path("/opt/google/chrome/chrome"),
                Path(shutil.which("node") or "missing"),
                ROOT / "web/node_modules/playwright-core",
                ROOT / "web/node_modules/axe-core/axe.min.js",
                (Path("/usr/share/fonts/truetype/dejavu"), Path("/usr/share/fonts/truetype/liberation")),
            ),
            install=lambda *args, **kwargs: None,
            grant=object(),
            stop=lambda: False,
            snapshot=snapshot,
            remove_snapshot=lambda _item: None,
            visit=visit,
        )
        assert unstable.detail == "capture_unstable:1"
        image_bytes = baseline.images[key]
        saved = SimpleNamespace(
            digest="b" * 64,
            environment=baseline.environment,
            images=(
                SimpleNamespace(
                    key=key, sha256=hashlib.sha256(image_bytes).hexdigest(), size_bytes=len(image_bytes)
                ),
            ),
        )

        def qa(revision):
            return run_browser_qa(
                docker=docker,
                clone=tmp_path,
                base_sha="base",
                candidate_sha=revision,
                plan=plan,
                pack=pack,
                prototype=None,
                workflow="refactor",
                config=config,
                tools=object(),
                install=lambda *args, **kwargs: None,
                baseline=cast(Baseline, saved),
                read_expected=lambda _key: image_bytes,
                grant=object(),
                stop=lambda: False,
                snapshot=snapshot,
                visit=visit,
                image=lambda *_args: browser,
                app_image=lambda _: node,
            )

        same = qa("same")
        assert same.qa is not None and same.qa.passed
        changed = qa("one-unit")
        assert changed.qa is not None and not changed.qa.passed
        assert changed.qa.visual_diff[0].ratio > 0 and not changed.qa.visual_diff[0].passed
    finally:
        for volume in volumes:
            docker.run("volume", "rm", volume, check=False)
        assert not docker.owned("container") and not docker.owned("network") and not docker.owned("volume")
