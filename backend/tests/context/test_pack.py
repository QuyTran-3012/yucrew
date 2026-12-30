import json
import os
import subprocess
import sys

from aegisflow.context.pack import build_pack, slice_pack
from aegisflow.context.source_tree import SourceTree


def test_pack_and_direct_slice(repo):
    root, _, commit = repo
    sha = commit(
        {
            "package.json": b'{"scripts":{"test":"echo test"}}',
            "src/lib/planner.ts": b'import { helper } from "./helper";\nexport function plan() {}\n',
            "src/lib/helper.ts": b"export const helper = 1;\n",
            "src/other.tsx": b"export function Other() {}\n",
            "backend/main.py": b"class Service:\n    def run(self): pass\n",
        }
    )
    tree = SourceTree(root, sha)
    pack = build_pack(tree, "a" * 64)
    assert pack == build_pack(tree, "a" * 64)
    assert pack.commands["test"] == "npm run test"
    assert "plan" in pack.symbols["src/lib/planner.ts"]
    assert "Service.run" in pack.symbols["backend/main.py"]
    sliced = slice_pack(pack, tree, ("src/lib/planner.ts",))
    assert set(sliced.paths) == {"src/lib/planner.ts", "src/lib/helper.ts"}


def test_commands_and_design(repo):
    root, _, commit = repo
    sha = commit(
        {
            "with space/package.json": b'{"scripts":{"test":"private text"}}',
            "pnpm-lock.yaml": b"",
            "pyproject.toml": b"[tool.ruff]\n[tool.pytest.ini_options]\n",
            "src/theme.css": b":root { --color: red; --color: blue; }",
            "src/components/Widget.tsx": b"export function Widget() {}",
            ".storybook/main.js": b"",
        }
    )
    pack = build_pack(SourceTree(root, sha), "a" * 64)
    assert pack.commands["test"] == "pytest"
    assert pack.commands["lint"] == "ruff check ."
    assert pack.design_system.tokens["color"] == "blue"
    assert pack.design_system.components[0].name == "Widget"
    assert pack.design_system.preview_mode == "storybook"


def test_secret_file_and_instruction_scope(repo):
    root, _, commit = repo
    secret = b"AKIA" + b"1234567890ABCDEF"
    sha = commit(
        {
            "AGENTS.md": b"@missing.md\n",
            "nested/context.md": b"not a rule",
            "nested/AGENTS.md": secret,
            "bad.ts": b"export const visible = 1;\n" + secret,
        }
    )
    pack = build_pack(SourceTree(root, sha), "a" * 64)
    assert "bad.ts" in pack.tree
    assert "bad.ts" not in pack.symbols
    assert {item.path for item in pack.rule_sources} == {"AGENTS.md"}


def test_pack_digest_and_size(repo, monkeypatch):
    import aegisflow.context.pack as module
    from aegisflow.contracts.base import canonical_json

    root, _, commit = repo
    tree = SourceTree(root, commit({"x.ts": b"export const X = 1;"}))
    pack = build_pack(tree, "a" * 64)
    assert pack.size_bytes == len(canonical_json(pack.model_dump(mode="json", exclude={"size_bytes"})))
    assert pack != build_pack(tree, "b" * 64)
    monkeypatch.setattr(module, "EXTRACTOR_VERSION", "2")
    assert pack != build_pack(tree, "a" * 64)


def test_first_5000_paths_only(repo):
    root, _, commit = repo
    files = {f"a/{index:04}.txt": b"x" for index in range(5001)}
    files["z/package.json"] = b'{"scripts":{"test":"ignored"}}'
    pack = build_pack(SourceTree(root, commit(files)), "a" * 64)
    assert len(pack.tree) == 5000
    assert "omitted: 2" in pack.summary
    assert "test" not in pack.commands


def test_quoted_command_and_unicode_names(repo):
    root, _, commit = repo
    sha = commit(
        {
            "thư mục/package.json": b'{"scripts":{"test":"hidden"}}',
            "thư mục/pnpm-lock.yaml": b"",
            "-dash.ts": b"export const $store = 1;",
            "line\nname": b"ignored",
        }
    )
    pack = build_pack(SourceTree(root, sha), "a" * 64)
    assert pack.commands["test"] == "cd 'thư mục' && pnpm run test"
    assert "-dash.ts" in pack.tree
    assert "line\nname" not in pack.tree


def test_workspace_uses_parent_lockfile_and_empty_token_is_skipped(repo):
    root, _, commit = repo
    sha = commit(
        {
            "pnpm-lock.yaml": b"",
            "web/package.json": b'{"scripts":{"build":"x"}}',
            "a.css": b":root { --empty: ; --ok: 1px; }",
        }
    )
    pack = build_pack(SourceTree(root, sha), "a" * 64)
    assert pack.commands["build"] == "cd web && pnpm run build"
    assert dict(pack.design_system.tokens) == {"ok": "1px"}


def test_secret_file_gives_no_token_or_command(repo):
    root, _, commit = repo
    secret = "AKIA" + "1234567890ABCDEF"
    sha = commit(
        {
            "package.json": json.dumps({"scripts": {"test": secret}}).encode(),
            "a.css": f":root {{ --key: {secret}; }}".encode(),
        }
    )
    pack = build_pack(SourceTree(root, sha), "a" * 64)
    assert not pack.commands and not pack.design_system.tokens
    assert secret not in pack.model_dump_json()


def test_other_clone_and_hash_seed_give_equal_bytes(repo, tmp_path):
    root, _, commit = repo
    sha = commit(
        {
            "package.json": b'{"scripts":{"test":"x","lint":"y"},"dependencies":{"next":"1","react":"2"}}',
            "src/components/A.tsx": b"export const A = 1;\nexport const B = 2;",
            "a.css": b":root { --x: 1; --y: 2; }",
        }
    )
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(root), str(other)], check=True)
    code = (
        "import sys, hashlib; from pathlib import Path\n"
        "from aegisflow.context.pack import build_pack\n"
        "from aegisflow.context.source_tree import SourceTree\n"
        "from aegisflow.contracts.base import canonical_json\n"
        "pack = build_pack(SourceTree(Path(sys.argv[1]), sys.argv[2]), 'a' * 64)\n"
        "print(hashlib.sha256(canonical_json(pack.model_dump(mode='json'))).hexdigest())"
    )
    outputs = {
        subprocess.run(
            [sys.executable, "-c", code, str(path), sha],
            env=os.environ | {"PYTHONHASHSEED": seed},
            check=True,
            capture_output=True,
        ).stdout
        for path, seed in ((root, "1"), (other, "2"))
    }
    assert len(outputs) == 1 and outputs != {b""}
