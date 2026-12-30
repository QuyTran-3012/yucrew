import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from aegisflow.contracts.artifacts import Repro
from aegisflow.contracts.entities import ErrorKind
from aegisflow.delivery.git import run_git
from aegisflow.execution.repro_stage import confirm_repro
from aegisflow.quality.scripts import load_scripts
from aegisflow.runtime.docker import Docker
from aegisflow.runtime.sandbox import Grant


@pytest.mark.parametrize("syntax", [False, True])
def test_real_node_repro_on_req071(tmp_path, syntax):
    root = Path(__file__).resolve().parents[3]
    repo = tmp_path / "repo"
    shutil.copytree(root / "backend/tests/fixtures/req071/template", repo)
    env = {
        **os.environ,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@localhost",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@localhost",
    }
    for args in [("init", "-q"), ("add", "-A"), ("commit", "-qm", "base")]:
        subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", *args],
            cwd=repo,
            env=env,
            check=True,
            timeout=10,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    base = run_git(repo, "rev-parse", "HEAD").decode().strip()
    source = (
        "import test from 'node:test';\nimport assert from 'node:assert/strict';\n"
        "import { listNotes } from '../src/list-notes.mjs';\n"
        "import seed from '../data/seed.json' with { type: 'json' };\n"
        "test('wrong-limit', () => assert.equal(listNotes(seed, {}).items.length, 50));\n"
    )
    if syntax:
        source = "const = ;\n"
    path = repo / "test/repro.test.mjs"
    path.write_text(source)
    run_git(repo, "add", "-N", "test/repro.test.mjs")
    patch = run_git(repo, "diff", "--binary", "--no-ext-diff", "--no-textconv", "--", "test/repro.test.mjs")
    output = tmp_path / "output"
    output.mkdir()
    (output / "patch").write_bytes(patch)
    (output / "repro.json").write_text(
        Repro(
            test_id="test::wrong-limit",
            file="test/repro.test.mjs",
            test_sha256="a" * 64,
            command="node-test",
            exit_code=1,
            failure_signature="claim",
            output_tail="claim",
            failed_before_fix=True,
        ).model_dump_json()
    )
    install = uuid4().hex
    docker = Docker(install)
    grant = Grant(
        install_id=install,
        attempt_id="attempt",
        request_id="req",
        generation=1,
        policy_epoch=0,
        writable=False,
    )
    result = confirm_repro(
        docker=docker,
        clone=repo,
        stage_input=SimpleNamespace(base_sha=base, request_id="req", task_key="TASK-1", snapshot_id="snap"),
        plan=SimpleNamespace(required_suites=("node-test",)),
        scripts=load_scripts(root),
        grant=grant,
        output_dir=output,
        stop=lambda: False,
    )
    assert result == (ErrorKind.TEST_FAIL if syntax else None)
    assert (output / "patch").exists() is not syntax
    assert (output / "repro.json").exists() is not syntax
    for kind in ("container", "volume", "network"):
        assert docker.owned(kind) == ()
