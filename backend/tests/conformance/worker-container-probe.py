"""Tiêm model giả từ bind mount kiểm thử; image không chứa mã kiểm thử."""

import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from aegisflow.execution.claude_build import cli_builder
from aegisflow.orchestration import worker
from aegisflow.runtime.controller import TestEndpoint
from aegisflow.runtime.provider_egress import Trust

data = Path(os.environ["YUCREW_DATA_DIR"])
probe = json.loads((data / "probe-config.json").read_text())
os.environ["YUCREW_DATABASE_URL"] = Path(os.environ["YUCREW_DATABASE_URL_FILE"]).read_text().strip()
original = worker.RoutedAdapter


@contextmanager
def attached(_):
    yield SimpleNamespace(proxy_url="http://127.0.0.1:9", internal=probe["network"])


def builds(engine, settings, docker):
    build = cli_builder("claude", engine, settings, docker, network=attached)
    endpoint = TestEndpoint(origin="http://model:8080", trust=Trust(), network=probe["network"])
    return {"claude": lambda **options: build(**options, test_endpoint=endpoint)}


class Selected:
    def __init__(self, *args, **kwargs):
        self.routed = original(*args, **kwargs)
        self.fake = kwargs["fake"]
        self.registry = args[2]

    def real(self, stage):
        definition = self.registry.stages[stage.stage_id]
        return definition.scope == "task" and definition.role == "developer" and definition.kind == "llm"

    def executor(self, stage):
        return self.routed.executor(stage) if self.real(stage) else "simulated"

    def run(self, stage, output, stop):
        return (self.routed if self.real(stage) else self.fake).run(stage, output, stop)


sys.argv = ["worker", "--loop"]
with patch.object(worker, "builders", builds), patch.object(worker, "RoutedAdapter", Selected):
    sys.exit(worker.main())
