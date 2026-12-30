"""Fixture app thuộc biên lai, không thuộc nội dung gửi agent."""

import importlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from aegisflow.library.loader import LibraryError, parse, read_library
from aegisflow.library.receipts import samples

ROOT = Path(__file__).resolve().parents[3]


def test_app_files_change_sample_digest():
    item = {
        "path_pattern": "app/page.tsx",
        "content": "page",
        "test": "templates/page.test.mjs",
        "placeholders": [],
    }
    files = {item["test"]: "test", "templates/page.app/app/layout.tsx": "layout"}
    first = samples("template", item, files)[0]
    assert (
        first.samples_digest
        != samples("template", item, {**files, "templates/page.app/app/layout.tsx": "changed"})[
            0
        ].samples_digest
    )


def test_loader_and_validator_accept_owned_app_and_reject_orphan(tmp_path):
    root = tmp_path / "library"
    shutil.copytree(ROOT / "library", root)
    folder = root / "stacks/nextjs/templates/page.app/app"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "layout.tsx").write_text("layout")
    snapshot = read_library(root)
    content = parse(snapshot.files, snapshot.digest)
    assert all(
        "layout.tsx" not in item.content for stack in content.stacks for item in stack.file_templates.values()
    )
    result = subprocess.run(
        ["node", "tools/library/validate.mjs", str(root), "--json"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout
    orphan = root / "stacks/nextjs/templates/orphan.app/app"
    orphan.mkdir(parents=True)
    (orphan / "layout.tsx").write_text("layout")
    snapshot = read_library(root)
    with pytest.raises(LibraryError, match="unknown_file"):
        parse(snapshot.files, snapshot.digest)
    result = subprocess.run(
        ["node", "tools/library/validate.mjs", str(root), "--json"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert any(error["code"] == "file_unknown" for error in json.loads(result.stdout)["errors"])


def test_runner_copies_helper_files_into_sample(monkeypatch):
    import importlib.util
    from contextlib import ExitStack
    from types import SimpleNamespace

    spec = importlib.util.spec_from_file_location("bn5_runner", ROOT / "tools/library/sample_runner.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    captured = []

    def execute(_docker, _tmp, _profile, files, *_args, **_kwargs):
        captured.append(files)
        return {"accepted": True, "code": "matched", "expected": None, "seen": None}

    monkeypatch.setattr(module, "execute", execute)
    args = SimpleNamespace(
        library=ROOT / "library",
        stack="nextjs",
        command="template",
        identifier="nextjs-template-page",
        tools=None,
        write_receipts=False,
    )
    with ExitStack() as resources:
        module._run_library(args, object(), resources, {}, object())
    assert "app/layout.tsx" in captured[0]
    assert "app/sample/[slug]/page.tsx" in captured[0]


def test_a_test_template_owns_its_app_folder(tmp_path):
    root = tmp_path / "library"
    shutil.copytree(ROOT / "library", root)

    def errors():
        result = subprocess.run(
            ["node", "tools/library/validate.mjs", str(root), "--json"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        return [error["code"] for error in json.loads(result.stdout)["errors"]]

    snapshot = read_library(root)
    content = parse(snapshot.files, snapshot.digest)
    [stack] = [stack for stack in content.stacks if stack.metadata.id == "jest"]
    assert list(stack.test_templates) == ["test_template.spec.ts"]
    assert "node:child_process" not in stack.test_templates["test_template.spec.ts"].content
    assert errors() == []

    (root / "stacks/jest/other.app").mkdir()
    (root / "stacks/jest/other.app/main.test.mjs").write_text("orphan")
    snapshot = read_library(root)
    with pytest.raises(LibraryError, match="unknown_file"):
        parse(snapshot.files, snapshot.digest)
    assert errors() == ["file_unknown"]


def test_runner_starts_the_driver_of_a_test_template(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(ROOT / "tools/library"))
    runner = importlib.import_module("sample_runner")
    stacks = ROOT / "library/stacks"
    files, target = runner.test_template_files(stacks / "jest", "test_template.spec.ts")
    assert target == "main.test.mjs" and set(files) == {"main.test.mjs", "test_template.spec.ts"}
    files, target = runner.test_template_files(stacks / "prisma", "test_template.test.ts")
    assert target == "test_template.test.ts" and "prisma/schema.prisma" in files
    files, target = runner.test_template_files(stacks / "drizzle", "test_template.test.ts")
    assert target == "test_template.test.ts" and set(files) == {target}

    (tmp_path / "a.app").mkdir()
    (tmp_path / "a.test.ts").write_text("template")
    (tmp_path / "a.app/a.test.ts").write_text("other")
    with pytest.raises(runner.Rejected, match="sample_path"):
        runner.test_template_files(tmp_path, "a.test.ts")
