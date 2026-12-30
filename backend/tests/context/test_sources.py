import pytest

from aegisflow.context.source_tree import SourceRejected, SourceTree
from aegisflow.context.sources import collect


def test_imports_and_stable_redaction(repo):
    root, _, commit = repo
    sha = commit(
        {
            "AGENTS.md": b"@a.md\n@a.md\n",
            "a.md": b"@AGENTS.md\nmarker-for-repr\n",
            "web/src/AGENTS.md": b"nested\n",
            "other/AGENTS.md": b"other\n",
        }
    )
    tree = SourceTree(root, sha)
    bundle = collect(tree, ("web/src/**",), "stage")
    assert bundle == collect(tree, ("web/src/**",), "stage")
    assert [x.path for x in bundle.items] == ["AGENTS.md", "a.md", "web/src/AGENTS.md"]
    assert "marker-for-repr" not in repr(bundle)
    assert "marker-for-repr" not in str(bundle.model_dump())
    assert any(x.path == "memory.md" and x.reason == "not_found" for x in bundle.skipped)


def test_missing_import(repo):
    root, _, commit = repo
    sha = commit({"AGENTS.md": b"@absent.md\n"})
    with pytest.raises(SourceRejected, match="import_missing"):
        collect(SourceTree(root, sha), (), "stage")


def test_import_boundaries_and_fences(repo):
    root, _, commit = repo
    sha = commit(
        {
            "AGENTS.md": b"@../../etc/passwd\n@/etc/passwd\n@~/.claude/x\n@https://example.invalid/x\n```\n@missing\n```\n@a\n",
            "a": b"@b\n",
            "b": b"@c\n",
            "c": b"@d\n",
            "d": b"@e\n",
            "e": b"@f\n",
            "f": b"hidden",
        }
    )
    result = collect(SourceTree(root, sha), (), "stage")
    assert sum(item.reason == "import_outside" for item in result.skipped) == 4
    assert [item.path for item in result.items] == ["AGENTS.md", "a", "b", "c", "d", "e"]


def test_secret_skipped(repo, caplog):
    root, _, commit = repo
    secret = ("sk-" + "a" * 30).encode()
    sha = commit({"AGENTS.md": secret})
    bundle = collect(SourceTree(root, sha), (), "stage")
    assert any(item.reason == "secret" and item.required for item in bundle.skipped)
    assert secret.decode() not in repr(bundle) + caplog.text


@pytest.mark.parametrize(
    "allowed,expected",
    [
        ("web/src/**", True),
        ("web/src/a.ts", True),
        ("backend/**", False),
        ("**/*.ts", True),
        ("web/sr*", True),
        ("web/srcfoo/**", False),
        ("web/s/**", False),
    ],
)
def test_nested_scope(repo, allowed, expected):
    root, _, commit = repo
    sha = commit({"web/src/AGENTS.md": b"rule"})
    result = collect(SourceTree(root, sha), (allowed,), "stage")
    assert any(item.path == "web/src/AGENTS.md" for item in result.items) is expected


def test_ancestor_instruction_with_nested_files(repo):
    root, _, commit = repo
    sha = commit({"web/AGENTS.md": b"rule", "web/src/deep/a.ts": b"source"})
    result = collect(SourceTree(root, sha), ("web/src/deep/a.ts",), "stage")
    assert any(item.path == "web/AGENTS.md" for item in result.items)


def test_neighbour_with_the_same_prefix_is_outside(repo):
    root, _, commit = repo
    sha = commit({"web/srcfoo/AGENTS.md": b"rule"})
    assert not collect(SourceTree(root, sha), ("web/src/**",), "stage").items


def test_import_makes_an_optional_source_required(repo):
    root, _, commit = repo
    secret = ("sk-" + "a" * 30).encode()
    sha = commit(
        {"context.md": b"index", "memory.md": secret, "web/AGENTS.md": b"@../context.md\n@../memory.md\n"}
    )
    bundle = collect(SourceTree(root, sha), ("web/**",), "stage")
    assert next(item for item in bundle.items if item.path == "context.md").required
    assert next(item for item in bundle.skipped if item.path == "memory.md").required
