"""Ứng dụng mẫu và worker dùng cho nghiệm thu UI thật."""

import hashlib
import json
import shutil
from pathlib import Path

from sqlalchemy import select

from aegisflow.context.config import ContextConfig
from aegisflow.contracts.artifacts import Plan, digest_of
from aegisflow.db import tables as t
from aegisflow.delivery.git import apply_patch, commit_tree, run_git
from aegisflow.execution.system_stages import SystemStages
from aegisflow.orchestration.outputs import adapter_outputs, file_name
from aegisflow.runtime.docker import Docker
from tests.orchestration.conftest import REGISTRY
from tests.orchestration.qa_repair_support import QaWorker

ROOT = Path(__file__).resolve().parents[3]
APP = """const h=require('http');
h.createServer((q,s)=>{s.setHeader('content-type','text/html');
s.end(q.url==='/ready'?'ok':'<html lang="en"><head><title>Fixture</title></head>'+
'<body><main><h1>Ready</h1><p data-testid="ready">Ready</p>BUTTON</main></body></html>')
}).listen(process.env.PORT,process.env.HOST);
"""
BUTTON = '<button data-testid="new-button" type="button">Continue</button>'


def sample_repository(tmp_path):
    clone = tmp_path / "sample"
    clone.mkdir()
    run_git(clone, "init", "-q", "-b", "main")
    run_git(clone, "config", "user.name", "Test")
    run_git(clone, "config", "user.email", "test@localhost")
    (clone / "app.js").write_text(APP.replace("BUTTON", ""))
    (clone / "README.md").write_text("Ứng dụng UI mẫu ngoại tuyến.\n")
    run_git(clone, "add", "--", "app.js", "README.md")
    run_git(clone, "commit", "-qm", "base")
    return clone, run_git(clone, "rev-parse", "HEAD").decode().strip()


def make_system(engine, store, settings, root, binding, install_id):
    ui = root / "config/ui"
    ui.mkdir(parents=True)
    config = {
        "build": ["node", "-e", "void 0"],
        "start": ["node", "app.js"],
        "port": 8138,
        "ready_path": "/ready",
        "locale": "en-US",
        "theme": "light",
        "timezone": "UTC",
        "now": "2020-01-01T00:00:00Z",
        "preview_files": ["preview/"],
        "states": {"default": {"ready": {"test_id": "ready"}}},
        "behaviours": {
            "new-button": {
                "route": "/",
                "state": "default",
                "steps": [{"type": "click", "target": {"test_id": "new-button"}}],
            }
        },
    }
    data = json.dumps(config).encode()
    (ui / f"{binding}.yaml").write_bytes(data)
    configured = settings.model_copy(
        update={
            "dependencies": "off",
            "github": "simulated",
            "browser_chrome": Path("/opt/google/chrome/chrome"),
            "browser_node": Path(shutil.which("node") or "/missing"),
            "browser_playwright": ROOT / "web/node_modules/playwright-core",
            "browser_axe": ROOT / "web/node_modules/axe-core/axe.min.js",
            "browser_fonts": "/usr/share/fonts/truetype/dejavu:/usr/share/fonts/truetype/liberation",
        }
    )
    return SystemStages(
        engine,
        store,
        configured,
        root=root,
        docker=Docker(install_id),
        registry=REGISTRY,
        context_config=ContextConfig(
            profiles={}, skills=(), scripts={}, prompts={}, digest=hashlib.sha256(data).hexdigest()
        ),
    )


class UiWorker(QaWorker):
    def __init__(self, system, clone, *, missing_button=False):
        super().__init__(system, clone)
        self.missing_button = missing_button
        self.steps = []

    def implementation_between_qa(self):
        first, second = (i for i, outputs in enumerate(self.steps) if "browser_qa" in outputs)
        return sum("diff" in outputs for outputs in self.steps[first + 1 : second])

    def patch(self, content, *, preview=False):
        (self.clone / "app.js").write_text(content)
        paths = ["app.js"]
        if preview:
            folder = self.clone / "preview"
            folder.mkdir(exist_ok=True)
            (folder / "button.html").write_text(BUTTON)
            paths.append("preview/button.html")
        run_git(self.clone, "add", "--", *paths)
        patch = run_git(self.clone, "diff", "--cached", "--binary", "HEAD", "--", *paths)
        run_git(self.clone, "reset", "--quiet", "HEAD", "--", *paths)
        (self.clone / "app.js").write_text(APP.replace("BUTTON", ""))
        if preview:
            (self.clone / "preview/button.html").unlink()
        return patch

    def run(self, stage_input, output_dir, stop):
        outputs = adapter_outputs(REGISTRY.stages[stage_input.stage_id], stage_input.workflow)
        self.steps.append(outputs)
        result = super().run(stage_input, output_dir, stop)
        if "plan" in outputs:
            path = output_dir / file_name("plan")
            plan = Plan.model_validate_json(path.read_bytes())
            tasks = []
            for task in plan.tasks:
                assert task.ui is not None
                ui = task.ui.model_copy(
                    update={
                        "routes": ("/",),
                        "states": ("default",),
                        "new_components": ("app.js",),
                        "preview_files": ("preview/button.html",),
                    }
                )
                tasks.append(task.model_copy(update={"allowed_files": ("app.js",), "ui": ui}))
            plan = plan.model_copy(update={"tasks": tuple(tasks)})
            path.write_text(plan.model_copy(update={"digest": digest_of(plan, {"digest"})}).model_dump_json())
        if {"patch", "prototype"} <= outputs:
            patch = self.patch(APP.replace("BUTTON", BUTTON), preview=True)
            (output_dir / file_name("patch")).write_bytes(patch)
            path = output_dir / file_name("prototype")
            prototype = json.loads(path.read_bytes())
            prototype.update(
                patch_sha256=hashlib.sha256(patch).hexdigest(),
                states=["default"],
                preview_urls=["http://localhost/"],
                components={"reused": [], "created": [{"name": "NewButton", "path": "app.js"}]},
                preview_only_files=["preview/button.html"],
                changes=[{"path": "app.js", "task_key": "TASK-001"}],
            )
            path.write_text(json.dumps(prototype))
            return result.model_copy(update={"head_sha": None})
        if {"diff", "handoff"} <= outputs:
            content = APP.replace("BUTTON", "" if self.missing_button else BUTTON)
            if self.missing_button:
                content += f"// Implementation revision {self.implement_runs}\n"
            patch = self.patch(content)
            (output_dir / file_name("diff")).write_bytes(patch)
            path = output_dir / file_name("handoff")
            path.write_text(json.dumps(json.loads(path.read_bytes()) | {"changed_files": ["app.js"]}))
            with self.system.engine.connect() as conn:
                at = conn.scalar(
                    select(t.request.c.created_at).where(t.request.c.id == stage_input.request_id)
                )
            tree = apply_patch(self.clone, stage_input.base_sha, patch)
            head = commit_tree(
                self.clone,
                tree,
                stage_input.base_sha,
                message=f"{stage_input.request_key}: {' '.join(stage_input.title.splitlines())}",
                at=at,
            )
            return result.model_copy(update={"head_sha": head})
        return result
