import time

import pytest

from aegisflow.context.pack import build_pack
from aegisflow.context.slicing import slice_pack
from aegisflow.context.source_tree import SourceTree


def test_direct_imports_and_glob(repo):
    root, _, commit = repo
    sha = commit(
        {
            "tsconfig.json": b'{"compilerOptions":{"baseUrl":".","paths":{"@/*":["src/*"]},},}',
            "src/main.ts": b'import x, { y } from "@/lib/a.js";\nrequire("./lib/b");',
            "src/lib/a.ts": b'import "./deep";',
            "src/lib/b.ts": b"",
            "src/lib/deep.ts": b"",
            "src/lib/nested/other.ts": b"",
        }
    )
    tree = SourceTree(root, sha)
    pack = build_pack(tree, "a" * 64)
    result = slice_pack(pack, tree, ("src/main.ts",))
    assert set(result.paths) == {"src/main.ts", "src/lib/a.ts", "src/lib/b.ts"}
    assert "src/lib/nested/other.ts" not in slice_pack(pack, tree, ("src/lib/*.ts",)).paths
    assert slice_pack(pack, tree, ("src/new.ts",)).new == ("src/new.ts",)


def test_python_direct_imports(repo):
    root, _, commit = repo
    sha = commit(
        {
            "src/pkg/main.py": b"from . import helper\nfrom pkg import other\n",
            "src/pkg/helper.py": b"import pkg.deep\n",
            "src/pkg/other.py": b"",
            "src/pkg/deep.py": b"",
        }
    )
    tree = SourceTree(root, sha)
    result = slice_pack(build_pack(tree, "a" * 64), tree, ("src/pkg/main.py",))
    assert set(result.paths) == {"src/pkg/main.py", "src/pkg/helper.py", "src/pkg/other.py"}


def test_alias_survives_glob_strings_comments_and_shared_directory(repo, monkeypatch):
    root, _, commit = repo
    files = {
        "tsconfig.json": b"""{
  // comment with "quotes"
  "compilerOptions": { "paths": { "@/*": ["./src/*"], }, }, /* block */
  "include": ["next-env.d.ts", "**/*.ts", "**/*.tsx"],
}""",
        "src/lib/planner.ts": b'import { a } from "@/util/a";\nimport "../../../../etc/passwd";\n',
        "src/util/a.ts": b'import { b } from "@/lib/planner";\n',
        "src/view.tsx": b"export const View = 1;\n",
    }
    files |= {f"src/lib/f{index}.ts": b"" for index in range(30)}
    tree = SourceTree(root, commit(files))
    pack = build_pack(tree, "a" * 64)
    assert slice_pack(pack, tree, ("src/lib/planner.ts",)).paths == ("src/lib/planner.ts", "src/util/a.ts")
    real, calls = tree.read_many, []
    monkeypatch.setattr(tree, "read_many", lambda *args: calls.append(args) or real(*args))
    slice_pack(pack, tree, ("src/lib/*.ts",))
    assert len(calls) == 2  # một lần cho file, một lần cho tsconfig


@pytest.mark.parametrize("config", [b"[]", b'{"compilerOptions": {"paths": [1]}}', b"{", b"[" * 100_000])
def test_broken_tsconfig_is_ignored(repo, config):
    root, _, commit = repo
    tree = SourceTree(root, commit({"tsconfig.json": config, "a.ts": b'import "./b";', "b.ts": b""}))
    assert slice_pack(build_pack(tree, "a" * 64), tree, ("a.ts",)).paths == ("a.ts", "b.ts")


def test_many_wildcards_stay_fast(repo):
    root, _, commit = repo
    tree = SourceTree(root, commit({"/".join("a" * 25) + "/x.ts": b""}))
    pack = build_pack(tree, "a" * 64)
    start = time.monotonic()
    assert slice_pack(pack, tree, ("/".join(["**", "a"] * 12) + "/y.ts",)).paths == ()
    assert time.monotonic() - start < 2


def test_public_matches_supports_recursive_globs():
    from aegisflow.context.slicing import matches

    assert matches("src/lib/planner.ts", "**/*.ts")
    assert not matches("src/lib/planner.ts", "**/*.tsx")
