"""Hợp đồng biên lai của runner và thư viện."""

import argparse
import importlib
import importlib.util
import json
from contextlib import ExitStack
from pathlib import Path

import pytest

from aegisflow.library.receipts import verify
from tests.k22.library_support import copy_unproven

ROOT = Path(__file__).resolve().parents[3]


def test_runner_receipt_verifies_for_one_check(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "sample_runner_a3d", ROOT / "tools/library/sample_runner.py"
    )
    assert spec and spec.loader
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    base = tmp_path / "stacks/nodejs"
    base.mkdir(parents=True)
    (base / "stack.yaml").write_text(json.dumps({"sample_profile": "nodejs", "checks_path": "checks.json"}))
    item = {
        "id": "one",
        "tool": "nodejs",
        "argv": ["node", "--check"],
        "receipt": None,
        "positive": ["p.js"],
        "negative": ["n.js"],
        "exceptions": ["e.js"],
    }
    (base / "checks.json").write_text(json.dumps([item]))
    files = {"p.js": "ok", "n.js": "// library-expected: error\nbad", "e.js": "ok"}
    for name, content in files.items():
        (base / name).write_text(content)

    def execute(_docker, _directory, _profile, values, target, _tool, expected, **_kwargs):
        return {
            "accepted": True,
            "target": target,
            "expected": expected,
            "samples_digest": runner.sha(runner.canonical(values)),
        }

    monkeypatch.setattr(runner, "execute", execute)
    args = argparse.Namespace(
        library=tmp_path, stack="nodejs", identifier=None, command="check", tools=None, write_receipts=False
    )
    with ExitStack() as resources:
        receipt = runner._run_library(args, object(), resources, {}, object())[0]
    data = runner.canonical(receipt)
    verify("check", item, files, data, runner.sha(data))


def test_prove_preserves_check_format_and_skips_current(tmp_path, monkeypatch):
    import sys

    sys.path.insert(0, str(ROOT / "tools/library"))
    prove = importlib.import_module("prove")
    runner = importlib.import_module("sample_runner")

    root = tmp_path / "library"
    copy_unproven(ROOT / "library", root)
    path = root / "stacks/typescript/checks.json"
    before = path.read_text()
    item = json.loads(before)[0]
    calls = []

    def execute(_docker, _directory, _profile, values, target, _tool, expected, **kwargs):
        calls.append(target)
        return {
            "accepted": True,
            "target": target,
            "expected": expected,
            "samples_digest": runner.sha(runner.canonical(values)),
            "tool_digest": "1" * 64,
            "image_digest": "2" * 64,
            "config_digest": "3" * 64,
        }

    monkeypatch.setattr(runner, "execute", execute)
    monkeypatch.setattr(
        prove,
        "current_pins",
        lambda *args: {"tool_digest": "1" * 64, "image_digest": "2" * 64, "config_digest": "3" * 64},
    )
    monkeypatch.setattr(runner, "shared_tools", lambda *_: __import__("contextlib").nullcontext(object()))
    args = argparse.Namespace(
        library=root, stack="typescript", identifier=item["id"], jobs=2, force=False, tools=None
    )
    assert prove.prove(args, object()) == 0
    after = path.read_text()
    restored = (
        after.replace('"' + "1" * 64 + '"', "null")
        .replace('"' + "2" * 64 + '"', "null")
        .replace('"' + "3" * 64 + '"', "null")
    )
    digest = json.loads(after)[0]["receipt"]
    assert restored.replace('"' + digest + '"', "null") == before
    assert len(calls) == 3
    assert prove.prove(args, object()) == 0
    assert len(calls) == 3 and path.read_text() == after
    from aegisflow.library.lifecycle import prepare

    prepare(root)
    pins = {"tool_digest": "1" * 64, "image_digest": "2" * 64, "config_digest": "3" * 64}
    for key in pins:
        with monkeypatch.context() as changed:
            changed.setattr(prove, "current_pins", lambda *args, key=key: pins | {key: "9" * 64})
            calls.clear()
            assert prove.prove(args, object()) == 0
            assert len(calls) == 3, key
    monkeypatch.setattr(runner, "runner_digest", lambda: "8" * 64)
    calls.clear()
    assert prove.prove(args, object()) == 0
    assert len(calls) == 3
    assert prove.prove(args, object()) == 0
    assert len(calls) == 3


def test_invalid_samples_produce_closed_command_error(tmp_path, monkeypatch, capsys):
    import sys

    sys.path.insert(0, str(ROOT / "tools/library"))
    runner = importlib.import_module("sample_runner")

    base = tmp_path / "stacks/nodejs"
    base.mkdir(parents=True)
    (base / "stack.yaml").write_text(json.dumps({"sample_profile": "nodejs", "checks_path": "checks.json"}))
    (base / "checks.json").write_text(
        json.dumps(
            [
                {
                    "id": "x",
                    "tool": "nodejs",
                    "argv": ["node", "--check"],
                    "positive": [],
                    "negative": [],
                    "exceptions": [],
                }
            ]
        )
    )
    monkeypatch.setattr(sys, "argv", ["sample_runner", "check", "nodejs", "--library", str(tmp_path)])
    monkeypatch.setattr(runner, "shared_tools", lambda *_: __import__("contextlib").nullcontext(object()))
    monkeypatch.setattr(runner, "cleanup", lambda *_: None)
    assert runner.main() == 1
    assert json.loads(capsys.readouterr().out)["code"] == "receipt_invalid"


def test_runner_digest_includes_helpers(monkeypatch, tmp_path):
    import shutil
    import sys

    sys.path.insert(0, str(ROOT / "tools/library"))
    runner = importlib.import_module("sample_runner")

    target = tmp_path / "tools/library"
    target.mkdir(parents=True)
    for name in (
        "sample_runner.py",
        "python_tools.py",
        "servers.py",
        "prove.py",
        "loader.mjs",
        "next.cjs",
        "app.cjs",
    ):
        shutil.copy(ROOT / "tools/library" / name, target / name)
    for name in (
        "backend/aegisflow/library/configuration.py",
        "backend/aegisflow/quality/junit.py",
        "backend/aegisflow/quality/repro.py",
        "backend/aegisflow/quality/runner.py",
        "backend/aegisflow/runtime/sandbox.py",
        "backend/aegisflow/runtime/tree.py",
        "backend/aegisflow/design/browser_image.py",
        "deploy/runtime/checks.Dockerfile",
    ):
        destination = tmp_path / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / name, destination)
    monkeypatch.setattr(runner, "ROOT", tmp_path)
    original = runner.runner_digest()
    with (target / "next.cjs").open("a") as out:
        out.write("\n")
    assert runner.runner_digest() != original
    original = runner.runner_digest()
    target2 = tmp_path / "backend/aegisflow/quality/repro.py"
    target2.write_text(target2.read_text() + "\n")
    assert runner.runner_digest() != original


def test_reprove_change_force_failure_and_unknown_files(tmp_path, monkeypatch):
    import contextlib
    import sys

    sys.path.insert(0, str(ROOT / "tools/library"))
    prove = importlib.import_module("prove")
    runner = importlib.import_module("sample_runner")

    root = tmp_path / "library"
    copy_unproven(ROOT / "library", root)
    path = root / "stacks/typescript/checks.json"
    checks = json.loads(path.read_text())
    ids = [checks[0]["id"], checks[1]["id"]]
    calls = []
    failing = set()
    pins = {"tool_digest": "1" * 64, "image_digest": "2" * 64, "config_digest": "3" * 64}

    def execute(_docker, _directory, _profile, values, target, _tool, expected, **kwargs):
        calls.append(target)
        accepted = target not in failing
        return {
            "accepted": accepted,
            "code": "wrong_reason",
            "target": target,
            "expected": expected,
            "samples_digest": runner.sha(runner.canonical(values)),
            **pins,
        }

    monkeypatch.setattr(runner, "execute", execute)
    monkeypatch.setattr(prove, "current_pins", lambda *args: pins)
    monkeypatch.setattr(runner, "shared_tools", lambda *_: contextlib.nullcontext(object()))
    args = argparse.Namespace(
        library=root, stack="typescript", identifier="selected", jobs=2, force=False, tools=None
    )
    # Chỉ chọn hai check để các case không ảnh hưởng phép thử.
    original_collect = prove.collect
    monkeypatch.setattr(
        prove,
        "collect",
        lambda root, stack, identifier: [e for e in original_collect(root, stack, None) if e[3]["id"] in ids],
    )
    assert prove.prove(args, object()) == 0
    assert len(calls) == 6
    folder = root / "receipts"
    previous_digest = json.loads(path.read_text())[0]["receipt"]
    (folder / "notes.txt").write_text("keep")
    sample = root / "stacks/typescript" / checks[0]["positive"][0]
    sample.write_text(sample.read_text() + "\n")
    assert prove.prove(args, object()) == 0
    assert len(calls) == 9
    assert not (folder / f"{previous_digest}.json").exists()
    args.force = True
    assert prove.prove(args, object()) == 0
    assert len(calls) == 15
    args.force = False
    failing.add(checks[0]["positive"][0])
    sample.write_text(sample.read_text() + "\n")
    assert prove.prove(args, object()) == 1
    assert json.loads(path.read_text())[0]["receipt"] is None
    assert (folder / "notes.txt").read_text() == "keep"


def test_interrupted_source_replace_leaves_valid_library(tmp_path, monkeypatch):
    import contextlib
    import sys

    import pytest

    sys.path.insert(0, str(ROOT / "tools/library"))
    prove = importlib.import_module("prove")
    runner = importlib.import_module("sample_runner")

    from aegisflow.library.lifecycle import prepare

    root = tmp_path / "library"
    copy_unproven(ROOT / "library", root)
    path = root / "stacks/nodejs/checks.json"
    before = path.read_bytes()
    item = json.loads(before)[0]
    pins = {"tool_digest": "1" * 64, "image_digest": "2" * 64, "config_digest": "3" * 64}
    monkeypatch.setattr(
        runner,
        "execute",
        lambda d, t, p, values, target, tool, expected, **kw: {
            "accepted": True,
            "target": target,
            "expected": expected,
            "samples_digest": runner.sha(runner.canonical(values)),
            **pins,
        },
    )
    monkeypatch.setattr(runner, "shared_tools", lambda *_: contextlib.nullcontext(object()))
    replace = prove.os.replace

    def interrupted(src, dest):
        if Path(dest) == path:
            raise OSError("interrupted")
        replace(src, dest)

    monkeypatch.setattr(prove.os, "replace", interrupted)
    args = argparse.Namespace(
        library=root, stack="nodejs", identifier=item["id"], jobs=2, force=False, tools=None
    )
    with pytest.raises(OSError):
        prove.prove(args, object())
    assert path.read_bytes() == before
    assert list((root / "receipts").glob("*.json"))
    prepare(root)


def test_lock_rejects_second_run(tmp_path, monkeypatch, capsys):
    import sys
    import threading
    from concurrent.futures import ThreadPoolExecutor

    sys.path.insert(0, str(ROOT / "tools/library"))
    prove = importlib.import_module("prove")

    entered = threading.Event()
    release = threading.Event()

    def hold(*args):
        entered.set()
        assert release.wait(5)
        return 0

    monkeypatch.setattr(prove, "_prove", hold)
    args = argparse.Namespace(library=tmp_path)
    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(prove.prove, args, object())
        assert entered.wait(5)
        assert prove.prove(args, object()) == 1
        release.set()
        assert result.result(timeout=5) == 0
    assert "library_locked" in capsys.readouterr().out


def test_docker_nodejs_check_on_library_copy(tmp_path):
    import subprocess
    import sys
    from uuid import uuid4

    sys.path.insert(0, str(ROOT / "tools/library"))
    prove = importlib.import_module("prove")
    runner = importlib.import_module("sample_runner")

    from aegisflow.library.lifecycle import prepare

    root = tmp_path / "library"
    copy_unproven(ROOT / "library", root)
    checks = json.loads((root / "stacks/nodejs/checks.json").read_text())
    args = argparse.Namespace(
        library=root, stack="nodejs", identifier=checks[0]["id"], jobs=2, force=False, tools=None
    )
    docker = runner.Docker("library-a3d-" + uuid4().hex)
    try:
        assert prove.prove(args, docker) == 0
        assert checks[0]["id"] in prepare(root).receipts
        result = subprocess.run(
            ["node", str(ROOT / "tools/library/validate.mjs"), str(root)],
            capture_output=True,
            check=False,
            timeout=30,
        )
        assert result.returncode == 0
        assert json.loads(result.stdout)["errors"] == []
    finally:
        runner.cleanup(docker)


def test_case_and_file_template_are_verified(tmp_path, monkeypatch):
    import contextlib
    import subprocess
    import sys

    sys.path.insert(0, str(ROOT / "tools/library"))
    prove = importlib.import_module("prove")
    runner = importlib.import_module("sample_runner")

    from aegisflow.library.lifecycle import prepare

    root = tmp_path / "library"
    copy_unproven(ROOT / "library", root)
    paths = [root / "stacks/nodejs/cases/01.json", root / "stacks/typescript/templates/service.json"]
    pins = {"tool_digest": "1" * 64, "image_digest": "2" * 64, "config_digest": "3" * 64}
    monkeypatch.setattr(
        runner,
        "execute",
        lambda d, t, p, values, target, tool, expected, **kw: {
            "accepted": True,
            "target": target,
            "expected": expected,
            "samples_digest": runner.sha(runner.canonical(values)),
            **pins,
        },
    )
    monkeypatch.setattr(runner, "shared_tools", lambda *_: contextlib.nullcontext(object()))
    for path in paths:
        item = json.loads(path.read_text())
        args = argparse.Namespace(
            library=root, stack=path.parents[1].name, identifier=item["id"], jobs=2, force=False, tools=None
        )
        assert prove.prove(args, object()) == 0
        updated = json.loads(path.read_text())
        assert updated["state"] == "verified"
        assert updated["verification"]["receipt_digest"]
        assert item["id"] in prepare(root).receipts
    result = subprocess.run(
        ["node", str(ROOT / "tools/library/validate.mjs"), str(root)],
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0 and not json.loads(result.stdout)["errors"]


def test_jobs_runs_two_samples_concurrently(tmp_path, monkeypatch):
    import contextlib
    import sys
    import threading

    sys.path.insert(0, str(ROOT / "tools/library"))
    prove = importlib.import_module("prove")
    runner = importlib.import_module("sample_runner")

    root = tmp_path / "library"
    copy_unproven(ROOT / "library", root)
    item = json.loads((root / "stacks/nodejs/checks.json").read_text())[0]
    barrier = threading.Barrier(2, timeout=5)
    lock = threading.Lock()
    count = 0
    pins = {"tool_digest": "1" * 64, "image_digest": "2" * 64, "config_digest": "3" * 64}

    def execute(d, t, p, values, target, tool, expected, **kw):
        nonlocal count
        with lock:
            count += 1
            ordinal = count
        if ordinal <= 2:
            barrier.wait()
        return {
            "accepted": True,
            "target": target,
            "expected": expected,
            "samples_digest": runner.sha(runner.canonical(values)),
            **pins,
        }

    monkeypatch.setattr(runner, "execute", execute)
    monkeypatch.setattr(runner, "shared_tools", lambda *_: contextlib.nullcontext(object()))
    args = argparse.Namespace(
        library=root, stack="nodejs", identifier=item["id"], jobs=2, force=False, tools=None
    )
    assert prove.prove(args, object()) == 0
    assert count == 3


def test_standalone_test_template_runs_each_time(tmp_path, monkeypatch, capsys):
    import contextlib
    import sys

    sys.path.insert(0, str(ROOT / "tools/library"))
    prove = importlib.import_module("prove")
    runner = importlib.import_module("sample_runner")

    root = tmp_path / "library"
    copy_unproven(ROOT / "library", root)
    monkeypatch.setattr(runner, "shared_tools", lambda *_: contextlib.nullcontext(object()))
    monkeypatch.setattr(prove, "collect", lambda *_: [])
    calls = []
    outcome = {"accepted": True}

    def execute(*args, **kwargs):
        calls.append(args[4])
        return outcome

    monkeypatch.setattr(runner, "execute", execute)
    args = argparse.Namespace(library=root, stack="nodejs", identifier=None, jobs=2, force=False, tools=None)
    assert prove.prove(args, object()) == 0
    assert capsys.readouterr().out == "nodejs-test-1 accepted\n"
    outcome = {"accepted": False, "code": "wrong_reason"}
    assert prove.prove(args, object()) == 1
    assert capsys.readouterr().out == "nodejs-test-1 wrong_reason\n"
    assert calls == ["test-template.test.mjs"] * 2


def test_every_proof_in_the_repository_is_still_current():
    """Không giả `current_pins`: đổi tool, image hay cấu hình mà quên chạy lại `prove` thì đỏ ở đây."""
    import sys

    from aegisflow.runtime.docker import Docker

    sys.path.insert(0, str(ROOT / "tools/library"))
    prove = importlib.import_module("prove")
    runner = importlib.import_module("sample_runner")
    if not (runner.TOOLS.is_dir() and runner.LIBRARY_TOOLS.is_dir() and runner.BROWSER.is_dir()):
        pytest.skip("sample tools are not installed")
    docker = Docker("library-pins")
    library, stale = ROOT / "library", []
    for base, _, kind, item in prove.collect(library, None, None):
        receipt = json.loads(prove._receipt(library, prove.proof_digest(kind, item)))
        pins = prove.current_pins(docker, base, kind, item, None)
        stale += [
            (item["id"], key)
            for key, value in pins.items()
            if any(run[key] != value for run in receipt["samples"])
        ]
    assert stale == []
