import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
import yaml
from pydantic import ValidationError

from aegisflow.context.source_tree import SourceTree
from aegisflow.contracts.entities import Scope
from aegisflow.quality.errors import ReportRejected
from aegisflow.quality.runner import CheckBlocked, checks_image, run_checks
from aegisflow.quality.scripts import CheckScript, load_scripts
from aegisflow.runtime.docker import Docker
from aegisflow.runtime.sandbox import Grant

ROOT = Path(__file__).resolve().parents[3]


def test_no_applicable_test_suite_has_a_specific_safe_reason():
    with pytest.raises(CheckBlocked, match="no_test_suite"):
        run_checks(
            cast(Docker, None),
            cast(SourceTree, SimpleNamespace(sha="a" * 40)),
            scripts=(),
            grant=cast(Grant, None),
            scope=Scope.REQUEST,
            snapshot_id="snapshot",
            head_sha="a" * 40,
            stop=lambda: False,
        )


def test_duplicate_suites_are_still_invalid():
    script = CheckScript(id="node-test", suite="unit", argv=("node", "{report}"), timeout_s=5, needs=())
    with pytest.raises(CheckBlocked, match="scripts_invalid"):
        run_checks(
            cast(Docker, None),
            cast(SourceTree, SimpleNamespace(sha="a" * 40)),
            scripts=(script, script),
            grant=cast(Grant, None),
            scope=Scope.REQUEST,
            snapshot_id="snapshot",
            head_sha="a" * 40,
            stop=lambda: False,
        )


def test_approved_scripts_and_context_compatibility():
    from aegisflow.context.config import load_context_config
    from aegisflow.orchestration.registry import load_registry

    scripts = load_scripts(ROOT)
    assert {s.id for s in scripts} == {"pytest", "node-test", "vitest"}
    node = next(s for s in scripts if s.id == "node-test")
    assert node.argv == (
        "node",
        "--test",
        "--test-reporter=junit",
        "--test-reporter-destination={report}",
        "--test-reporter=spec",
        "--test-reporter-destination=stdout",
    )
    vitest = next(s for s in scripts if s.id == "vitest")
    assert {"--reporter=default", "--reporter=junit", "--outputFile.junit={report}"} <= set(vitest.argv)
    assert load_context_config(ROOT, load_registry(ROOT), {}).scripts == {}
    with pytest.raises(ValidationError):
        node.timeout_s = 3


@pytest.mark.parametrize(
    "change",
    [
        {"extra": True},
        {"timeout_s": 0},
        {"timeout_s": 601},
        {"argv": "node --test"},
        {"argv": ["node", "{unknown}"]},
        {"needs": [{"path": "../escape"}]},
        {"needs": [{"module": "a;b"}]},
    ],
)
def test_script_rejects_invalid_configuration(change):
    data = dict(id="node-test", suite="unit", argv=["node", "{report}"], timeout_s=5, needs=[])
    with pytest.raises(ValidationError):
        CheckScript.model_validate({**data, **change})


@pytest.mark.parametrize("content", ["scripts: {}\nscripts: {}\n", "scripts: &x {}\n", "scripts: []\n"])
def test_loader_rejects_ambiguous_yaml(tmp_path, content):
    (tmp_path / "config").mkdir()
    (tmp_path / "config/scripts.yaml").write_text(content)
    with pytest.raises(ReportRejected) as error:
        load_scripts(tmp_path)
    assert error.value.code == "scripts_invalid"


def test_loader_rejects_wrong_id(tmp_path):
    (tmp_path / "config").mkdir()
    (tmp_path / "config/scripts.yaml").write_text(
        yaml.safe_dump(
            {
                "scripts": {
                    "wrong": dict(
                        id="node-test", suite="unit", argv=["node", "{report}"], timeout_s=5, needs=[]
                    )
                }
            }
        )
    )
    with pytest.raises(ReportRejected):
        load_scripts(tmp_path)


@pytest.mark.parametrize("missing", [0, 1])
def test_missing_base_never_builds_or_pulls(missing):
    class Images(Docker):
        calls = []

        def run(self, *args, **kwargs):
            assert args[:2] == ("image", "inspect")
            self.calls.append(args)
            return subprocess.CompletedProcess(args, int(len(self.calls) - 1 == missing), b"", b"")

    images = Images("missing-base")
    with pytest.raises(CheckBlocked, match="image_missing"):
        checks_image(images)
    assert len(images.calls) == missing + 1


def test_exit_checks_are_trusted_commands_and_never_plan_suites():
    from aegisflow.quality.scripts import load_commands

    checks = load_commands(ROOT)
    assert {check.id for check in checks} == {"typecheck", "lint", "build"}
    assert all("{report}" not in arg for check in checks for arg in check.argv)
    assert {script.suite for script in load_scripts(ROOT)} == {"pytest", "node-test", "vitest"}
    config = __import__("aegisflow.context.config", fromlist=["load_context_config"])
    from aegisflow.orchestration.registry import load_registry

    assert config.load_context_config(ROOT, load_registry(ROOT), {}).scripts == {}
