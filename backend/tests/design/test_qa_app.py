import hashlib
import shutil
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from aegisflow.design.baselines import Baseline, capture_environment
from aegisflow.design.browser import visit
from aegisflow.design.browser_image import BrowserTools, browser_image
from aegisflow.design.keys import comparison_key, fixture_version
from aegisflow.design.qa_stage import run_browser_qa
from aegisflow.design.ui_config import UiBehaviour, UiConfig, UiState, UiStep, UiTarget
from aegisflow.runtime.docker import Docker
from aegisflow.runtime.sandbox import Limits, Snapshot, ensure_image

ROOT = Path(__file__).resolve().parents[3]
APP = """const h=require('http');
h.createServer((q,s)=>{s.setHeader('content-type','text/html');
s.end(q.url==='/ready'?'ok':'<html lang=\"en\"><head><title>Fixture</title></head><body><main>'+
'<h1 style=\"color:COLOR\">Ready</h1><p data-testid=\"ready\">Ready</p>'+
'<script>SCRIPT</script></main></body></html>')
}).listen(process.env.PORT,process.env.HOST);
"""


@pytest.mark.skipif(shutil.which("docker") is None, reason="Docker CLI unavailable")
def test_real_capture_passes_changed_pixels_and_behaviour_fail(tmp_path):
    docker = Docker("qa-app-" + uuid.uuid4().hex)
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
    volumes: dict[str, str] = {}
    try:
        for name, colour, script in (
            ("base", "black", "void 0"),
            ("same", "black", "void 0"),
            ("colour", "red", "void 0"),
        ):
            volume = (
                docker.run("volume", "create", *docker.labels(role="qa-snapshot", revision=name))
                .stdout.decode()
                .strip()
            )
            docker.run(
                "run",
                "--pull",
                "never",
                "--rm",
                "-i",
                *docker.labels(role="qa-setup"),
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
                APP.replace("COLOR", colour).replace("SCRIPT", script),
                stdin=None,
            )
            volumes[name] = volume

        config = UiConfig(
            build=("node", "-e", "void 0"),
            start=("node", "app.js"),
            port=8138,
            ready_path="/ready",
            locale="en-US",
            theme="light",
            timezone="UTC",
            now=datetime(2020, 1, 1, tzinfo=UTC),
            states={"success": UiState(ready=UiTarget(test_id="ready"))},
        )
        key = comparison_key(
            "/", "success", (400, 300), "en-US", "light", fixture_version(config.states["success"])
        )
        baseline_snapshot = Snapshot(volume=volumes["base"], tree_digest="a" * 64)
        baseline_visit = visit(
            docker,
            browser.id,
            config,
            (key,),
            snapshot=baseline_snapshot,
            app_image=node,
            dependencies=None,
            limits=Limits(),
            deadline_s=120,
        )[0]
        assert baseline_visit.screenshot is not None
        baseline_image = baseline_visit.screenshot
        baseline = SimpleNamespace(
            digest="b" * 64,
            environment=capture_environment(browser, config),
            images=(
                SimpleNamespace(
                    key=key,
                    sha256=hashlib.sha256(baseline_image).hexdigest(),
                    size_bytes=len(baseline_image),
                ),
            ),
        )

        def run(candidate, run_config=config):
            def snapshot(_docker, _clone, sha, _grant, *, deadline_s):
                volume = volumes["base" if sha == "base" else candidate]
                return Snapshot(volume=volume, tree_digest="c" * 64), SimpleNamespace(cleanup=lambda: None)

            return run_browser_qa(
                docker=docker,
                clone=tmp_path,
                base_sha="base",
                candidate_sha="head",
                plan=object(),
                pack=object(),
                prototype=None,
                workflow="feature",
                config=run_config,
                tools=object(),
                install=lambda *a, **k: None,
                baseline=cast(Baseline, baseline),
                read_expected=lambda _: baseline_image,
                grant=object(),
                stop=lambda: False,
                prepare=lambda *a, **k: SimpleNamespace(keys=(key,)),
                snapshot=snapshot,
                visit=visit,
                image=lambda *a: browser,
                app_image=lambda _: node,
            )

        same = run("same")
        colour = run("colour")
        behaviour_config = config.model_copy(
            update={
                "behaviours": {
                    "missing-button": UiBehaviour(
                        route="/",
                        state="success",
                        steps=(UiStep(type="click", target=UiTarget(test_id="missing")),),
                    )
                }
            }
        )
        behaviour = run("same", behaviour_config)
        assert same.qa is not None
        assert same.qa.passed, (
            tuple((d.ratio, d.passed) for d in same.qa.visual_diff),
            same.qa.routes[0].console_errors,
            same.qa.routes[0].request_errors,
            tuple((a.rule, a.impact) for a in same.qa.routes[0].axe),
            same.qa.criteria,
        )
        assert colour.qa is not None and not colour.qa.passed and colour.qa.visual_diff
        assert behaviour.qa is not None and not behaviour.qa.passed
    finally:
        for volume in volumes.values():
            docker.run("volume", "rm", volume, check=False)
        assert not docker.owned("container")
        assert not docker.owned("network")
        assert not docker.owned("volume")
