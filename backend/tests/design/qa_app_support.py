"""App thật nhiều route và trạng thái, chạy qua run_browser_qa với trình duyệt thật."""

import json
import shutil
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import cast

from aegisflow.api.blobs import BlobStore
from aegisflow.contracts.artifacts import ContextPack, Plan
from aegisflow.design.baselines import Source, capture_environment, prepare_baseline, read_image
from aegisflow.design.browser import visit
from aegisflow.design.browser_image import BrowserTools, browser_image
from aegisflow.design.bundle import prepare_design
from aegisflow.design.keys import parse_key
from aegisflow.design.qa_stage import run_browser_qa
from aegisflow.design.ui_config import UiConfig, UiState, UiTarget, Viewport
from aegisflow.runtime.docker import Docker
from aegisflow.runtime.sandbox import Limits, Snapshot, ensure_image

ROOT = Path(__file__).resolve().parents[3]
ROUTES = ("/", "/preview", "/settings")
STATES = ("empty", "success")
# VARIANT: {"red": ["route state"], "error": ["route state"]}; mỗi ô có chữ riêng.
APP = """const h=require('http');const v=VARIANT;
h.createServer((q,s)=>{const u=new URL(q.url,'http://x');
if(u.pathname==='/ready')return s.end('ok');
const k=u.pathname+' '+(u.searchParams.get('s')||'success');
s.setHeader('content-type','text/html');
s.end('<html lang="en"><head><title>Fixture</title><link rel="icon" href="data:,"></head><body><main>'+
'<h1 style="color:'+((v.red||[]).includes(k)?'red':'black')+'">Page '+k+'</h1>'+
'<p data-testid="ready">Ready</p>'+
((v.error||[]).includes(k)?'<script>console.error("broken widget")</script>':'')+
'</main></body></html>')}).listen(process.env.PORT,process.env.HOST);
"""


def state(route_key: str) -> tuple[str, str]:
    parts = parse_key(route_key)
    return parts.route, "empty" if parts.state == "empty" else "success"


def config(*states: str) -> UiConfig:
    fixtures = {
        "success": UiState(ready=UiTarget(test_id="ready")),
        "empty": UiState(ready=UiTarget(test_id="ready"), query={"s": "empty"}),
    }
    return UiConfig(
        build=("node", "-e", "void 0"),
        start=("node", "app.js"),
        port=8139,
        ready_path="/ready",
        locale="en-US",
        theme="light",
        timezone="UTC",
        now=datetime(2020, 1, 1, tzinfo=UTC),
        viewports=(Viewport(width=400, height=300),),
        states={name: fixtures[name] for name in states},
    )


def plan(routes=ROUTES, states=STATES):
    ui = SimpleNamespace(routes=routes, states=states)
    return SimpleNamespace(tasks=(SimpleNamespace(key="screens", ui=ui),))


PACK = SimpleNamespace(design_system=SimpleNamespace(tokens=()))


class Lab:
    def __init__(self, root: Path):
        self.root = root
        self.docker = Docker("qa-routes-" + uuid.uuid4().hex)
        self.node = ensure_image(self.docker, "node.Dockerfile")
        self.browser = browser_image(
            self.docker,
            BrowserTools(
                Path("/opt/google/chrome/chrome"),
                Path(shutil.which("node") or "missing"),
                ROOT / "web/node_modules/playwright-core",
                ROOT / "web/node_modules/axe-core/axe.min.js",
                (Path("/usr/share/fonts/truetype/dejavu"), Path("/usr/share/fonts/truetype/liberation")),
            ),
        )
        self.store = BlobStore(root / "blobs")
        self.volumes: dict[str, Snapshot] = {}

    def app(self, **variant) -> Snapshot:
        name = json.dumps(variant, sort_keys=True)
        if name not in self.volumes:
            docker = self.docker
            volume = docker.run("volume", "create", *docker.labels(role="qa-snapshot")).stdout.decode()
            docker.run(
                "run",
                "--pull",
                "never",
                "--rm",
                *docker.labels(role="qa-setup"),
                "--network",
                "none",
                "--user",
                "0:0",
                "--mount",
                f"type=volume,src={volume.strip()},dst=/checkout",
                "--entrypoint",
                "node",
                self.node,
                "-e",
                "const f=require('fs');f.chownSync('/checkout',10001,10001);"
                "f.writeFileSync('/checkout/app.js',process.argv[1])",
                APP.replace("VARIANT", name),
            )
            self.volumes[name] = Snapshot(volume=volume.strip(), tree_digest="a" * 64)
        return self.volumes[name]

    def baseline(self, snapshot: Snapshot, cfg: UiConfig, keys, *, source: Source = "base"):
        """Ảnh chuẩn đi qua đúng đường lưu và đọc blob của sản phẩm."""
        visits = visit(
            self.docker,
            self.browser.id,
            cfg,
            keys,
            snapshot=snapshot,
            app_image=self.node,
            dependencies=None,
            limits=Limits(),
            deadline_s=180,
        )
        return prepare_baseline(
            self.store,
            source=source,
            base_sha="0" * 40,
            environment=capture_environment(self.browser, cfg),
            images={v.key: v.screenshot for v in visits if v.screenshot is not None},
        )

    def keys(self, cfg: UiConfig, planned=None) -> tuple[str, ...]:
        bundle = prepare_design(
            cast(Plan, planned or plan()),
            cast(ContextPack, PACK),
            cfg,
            workflow="feature",
            dropped_tasks=(),
            provided=frozenset(),
        )
        return bundle.keys

    def qa(self, candidate: Snapshot, cfg: UiConfig, baseline, *, planned=None):
        return run_browser_qa(
            docker=self.docker,
            clone=self.root,
            base_sha="base",
            candidate_sha="head",
            plan=planned or plan(),
            pack=PACK,
            prototype=None,
            workflow="feature",
            config=cfg,
            tools=object(),
            install=lambda *a, **k: None,
            baseline=baseline,
            read_expected=lambda key: read_image(self.store, baseline, key),
            grant=object(),
            stop=lambda: False,
            snapshot=lambda *a, **k: (candidate, SimpleNamespace(cleanup=lambda: None)),
            image=lambda *a: self.browser,
            app_image=lambda _: self.node,
            remove_snapshot=lambda _: None,  # volume dùng lại giữa các ca; close() xóa
        )

    def close(self) -> None:
        for snapshot in self.volumes.values():
            self.docker.run("volume", "rm", snapshot.volume, check=False)
        assert not self.docker.owned("container")
        assert not self.docker.owned("network")
        assert not self.docker.owned("volume")
