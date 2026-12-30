import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = ROOT / "backend/tests/fixtures/req071"
BUILDER = ROOT / "scripts/build-req071.py"


def _node_or_skip() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required for REQ-071 fixture tests")
    return node


def _build(target: Path, *, home: Path, umask: int) -> dict:
    home.mkdir(parents=True, exist_ok=True)
    (home / ".gitconfig").write_text("[user]\n\tname = Untrusted Config\n")
    previous = os.umask(umask)
    try:
        result = subprocess.run(
            [sys.executable, str(BUILDER), str(target)],
            cwd=ROOT,
            env={"PATH": os.environ["PATH"], "HOME": str(home)},
            check=True,
            capture_output=True,
            text=True,
        )
    finally:
        os.umask(previous)
    return json.loads(result.stdout)


def _oracle(node: str, repository: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [node, str(FIXTURE / "oracle.mjs"), str(repository)],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )


def test_req071_build_is_reproducible_and_oracle_is_external(tmp_path: Path) -> None:
    node = _node_or_skip()
    first = _build(tmp_path / "first", home=tmp_path / "home-a", umask=0o022)
    second = _build(tmp_path / "second", home=tmp_path / "home-b", umask=0o077)
    assert first == second
    manifest = json.loads((FIXTURE / "manifest.json").read_text())
    assert first["commit"] == manifest["expectedCommit"]
    assert first["tree"] == manifest["expectedTree"]
    assert first["seedSha256"] == manifest["seedSha256"]
    assert first["templateSha256"] == manifest["templateSha256"]
    assert hashlib.sha256((FIXTURE / "oracle.mjs").read_bytes()).hexdigest() == manifest["oracleSha256"]
    assert not (tmp_path / "first" / "oracle.mjs").exists()
    assert hashlib.sha256((FIXTURE / "receipts.json").read_bytes()).hexdigest() == manifest["receiptsSha256"]

    own_tests = subprocess.run(
        [node, "--test", "test/list-notes.test.mjs"],
        cwd=tmp_path / "first",
        check=False,
        capture_output=True,
        text=True,
    )
    assert own_tests.returncode == 0, own_tests.stdout + own_tests.stderr

    base_oracle = _oracle(node, tmp_path / "first")
    assert base_oracle.returncode == 1
    assert json.loads(base_oracle.stdout)["checks"][0] == {
        "id": "default-limit",
        "passed": False,
    }

    candidate = tmp_path / "candidate"
    shutil.copytree(tmp_path / "first", candidate)
    source = candidate / "src/list-notes.mjs"
    old_default = "limit === undefined ? 25 : limit"
    new_default = "limit === undefined ? 50 : limit"
    source.write_text(source.read_text().replace(old_default, new_default))
    test_file = candidate / "test/list-notes.test.mjs"
    test_file.write_text(test_file.read_text().replace("length, 25", "length, 50"))
    passing_oracle = _oracle(node, candidate)
    assert passing_oracle.returncode == 0, passing_oracle.stdout + passing_oracle.stderr
    assert json.loads(passing_oracle.stdout)["passed"] is True


def test_req071_oracle_rejects_ignored_limit_and_changed_error(tmp_path: Path) -> None:
    node = _node_or_skip()
    _build(tmp_path / "repo", home=tmp_path / "home", umask=0o022)
    source = tmp_path / "repo/src/list-notes.mjs"
    original = source.read_text()
    old_default = "const requestedLimit = limit === undefined ? 25 : limit;"
    fixed_default = "const requestedLimit = 25;"
    source.write_text(original.replace(old_default, fixed_default))
    ignored_limit = _oracle(node, tmp_path / "repo")
    assert ignored_limit.returncode == 1
    assert any(not check["passed"] for check in json.loads(ignored_limit.stdout)["checks"])

    source.write_text(original.replace('error.code = "limit_invalid"', 'error.code = "different_code"'))
    changed_error = _oracle(node, tmp_path / "repo")
    assert changed_error.returncode == 1
    assert any(not check["passed"] for check in json.loads(changed_error.stdout)["checks"])


def test_req071_builder_rejects_non_empty_target(tmp_path: Path) -> None:
    target = tmp_path / "existing"
    target.mkdir()
    (target / "keep.txt").write_text("unchanged")
    result = subprocess.run(
        [sys.executable, str(BUILDER), str(target)],
        cwd=ROOT,
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path)},
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert (target / "keep.txt").read_text() == "unchanged"


def test_req071_oracle_rejects_a_changed_order(tmp_path: Path) -> None:
    node = _node_or_skip()
    _build(tmp_path / "repo", home=tmp_path / "home", umask=0o022)
    source = tmp_path / "repo/src/list-notes.mjs"
    changed = source.read_text().replace("undefined ? 25", "undefined ? 50")
    source.write_text(changed.replace("right.id.localeCompare(left.id)", "left.id.localeCompare(right.id)"))
    result = json.loads(_oracle(node, tmp_path / "repo").stdout)
    failed = {check["id"] for check in result["checks"] if not check["passed"]}
    assert failed == {"default-limit", "limit-five", "limit-sixty", "offset"}
