from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from aegisflow.quality.current_state import (
    CurrentStateError,
    GitTree,
    Targets,
    check_citations,
    check_variants,
    check_write_scope,
    documents,
)


def git(repo: Path, *args: str, input: bytes | None = None) -> bytes:
    return subprocess.run(["git", *args], cwd=repo, input=input, check=True, capture_output=True).stdout


def init_repo(tmp_path: Path, files: dict[str, bytes]) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "user.email", "test@example.invalid")
    for name, content in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    git(repo, "add", "--all")
    git(repo, "-c", "core.hooksPath=/dev/null", "commit", "--allow-empty", "-qm", "fixture")
    return repo, git(repo, "rev-parse", "HEAD").decode().strip()


def commit(repo: Path, message: str) -> str:
    git(repo, "add", "--all")
    git(repo, "-c", "core.hooksPath=/dev/null", "commit", "-qm", message)
    return git(repo, "rev-parse", "HEAD").decode().strip()


def test_documents_default_targets_and_detects_both_button_patterns():
    result = documents(("src/LegacyButton.vue", "web/components/Button.tsx"))

    assert isinstance(result, Targets)
    assert result.write == ("docs/architecture/current-state.md", "docs/design-system.md")
    assert result.existing == ()


def test_documents_excludes_equivalent_existing_architecture(tmp_path: Path):
    existing = "docs/Architecture/Overview.MD"
    result = documents((existing, "src/a.ts"))

    assert result.write == ("docs/design-system.md",)
    assert result.existing == (existing,)


def test_documents_reports_nothing_to_write_when_both_exist():
    result = documents(("docs/architecture/current-state.md", "docs/design-system.md"))

    assert result.write == ()
    assert result.existing == ("docs/architecture/current-state.md", "docs/design-system.md")
    assert result.code == "documents_exist"


@pytest.mark.parametrize(
    ("before_files", "after_files", "reason", "path"),
    [
        ({}, {"extra.txt": b"x"}, "out_of_scope", "extra.txt"),
        ({"docs/design-system.md": b"x"}, {}, "deletion", "docs/design-system.md"),
        ({"docs/design-system.md": b"x"}, {"elsewhere.md": b"x"}, "deletion", "docs/design-system.md"),
        ({"docs/design-system.md": b"x"}, {"docs/design-system.md": b"x"}, "", ""),
    ],
)
def test_write_scope_refusals(tmp_path: Path, before_files, after_files, reason, path):
    before_repo, before = init_repo(tmp_path / "before", before_files)
    after_repo, after = init_repo(tmp_path / "after", after_files)
    targets = Targets(write=("docs/design-system.md",), existing=())

    if reason:
        with pytest.raises(CurrentStateError) as error:
            check_write_scope(
                GitTree(repo=before_repo, commit=before),
                GitTree(repo=after_repo, commit=after),
                targets,
            )
        assert error.value.code == reason
        assert error.value.path == path
    else:
        check_write_scope(
            GitTree(repo=before_repo, commit=before), GitTree(repo=after_repo, commit=after), targets
        )


@pytest.mark.parametrize("kind", ["mode", "symlink", "submodule", "folder"])
def test_write_scope_rejects_unsafe_target_objects(tmp_path: Path, kind: str):
    base = tmp_path / kind
    before_repo, before = init_repo(base / "before", {"docs/design-system.md": b"old"})
    after_repo, _ = init_repo(base / "after", {"docs/design-system.md": b"new"})
    if kind == "mode":
        (after_repo / "docs/design-system.md").chmod(0o755)
        git(after_repo, "add", "--all")
    elif kind == "symlink":
        target = after_repo / "docs/design-system.md"
        target.unlink()
        target.symlink_to("../../outside")
        git(after_repo, "add", "--all")
    elif kind == "submodule":
        git(after_repo, "add", "--all")
        git(
            after_repo,
            "update-index",
            "--add",
            "--cacheinfo",
            "160000," + "a" * 40 + ",docs/design-system.md",
        )
    else:
        targets = Targets(write=("docs",), existing=())
        with pytest.raises(CurrentStateError) as error:
            check_write_scope(
                GitTree(repo=before_repo, commit=before),
                GitTree(repo=after_repo, commit=git(after_repo, "rev-parse", "HEAD").decode().strip()),
                targets,
            )
        assert error.value.code == "target_not_file"
        assert error.value.path == "docs"
        return
    if kind == "submodule":
        git(after_repo, "-c", "core.hooksPath=/dev/null", "commit", "-qm", "unsafe")
        after = git(after_repo, "rev-parse", "HEAD").decode().strip()
    else:
        after = commit(after_repo, "unsafe")
    with pytest.raises(CurrentStateError) as error:
        check_write_scope(
            GitTree(repo=before_repo, commit=before),
            GitTree(repo=after_repo, commit=after),
            Targets(write=("docs/design-system.md",), existing=()),
        )
    assert error.value.code in {"mode_changed", "symlink", "submodule"}
    assert error.value.path == "docs/design-system.md"


def test_write_scope_rejects_unchanged_symlink_target(tmp_path: Path):
    repo, _ = init_repo(tmp_path, {})
    target = repo / "docs/design-system.md"
    target.parent.mkdir(parents=True)
    target.symlink_to("../../outside")
    git(repo, "add", "--all")
    git(repo, "-c", "core.hooksPath=/dev/null", "commit", "-qm", "symlink")
    symlink_commit = git(repo, "rev-parse", "HEAD").decode().strip()
    with pytest.raises(CurrentStateError) as error:
        check_write_scope(
            GitTree(repo=repo, commit=symlink_commit),
            GitTree(repo=repo, commit=symlink_commit),
            Targets(write=("docs/design-system.md",), existing=()),
        )
    assert error.value.code == "symlink"


@pytest.mark.parametrize("content", [b"\xff", b"x" * (20 * 1024 * 1024)])
def test_write_scope_rejects_non_utf8_or_oversized_document(tmp_path: Path, content: bytes):
    before_repo, before = init_repo(tmp_path / "before", {"docs/design-system.md": b"old"})
    after_repo, _ = init_repo(tmp_path / "after", {"docs/design-system.md": content})
    after = git(after_repo, "rev-parse", "HEAD").decode().strip()
    with pytest.raises(CurrentStateError):
        check_write_scope(
            GitTree(repo=before_repo, commit=before),
            GitTree(repo=after_repo, commit=after),
            Targets(write=("docs/design-system.md",), existing=()),
        )


def test_citations_validate_commit_paths_lines_and_quoted_vietnamese_names(tmp_path: Path):
    name = 'src/"Bản mẫu" file.ts'
    repo, head = init_repo(tmp_path, {name: b"one\ntwo\nthree\n"})
    text = f"## Facts\n\n- Component uses two variants. [{name}:1-3]\n"
    check_citations(text, repo, head)


def test_two_button_patterns_are_both_named_with_commit_citations(tmp_path: Path):
    first = "src/LegacyButton.vue"
    second = "web/components/Button.tsx"
    repo, head = init_repo(
        tmp_path, {first: b"<button>One</button>\n", second: b"export function Button() {}\n"}
    )
    text = (
        f"## Facts\n\n- The repo has both button patterns: `{first}` [src/LegacyButton.vue:1] "
        f"and `{second}` [web/components/Button.tsx:1].\n"
    )
    check_citations(text, repo, head)


def test_existing_architecture_document_is_omitted_and_keeps_its_bytes(tmp_path: Path):
    name = "docs/Architecture/Overview.MD"
    original = b"# Existing architecture\r\nDo not replace.\r\n"
    repo, head = init_repo(tmp_path, {name: original})
    targets = documents((name,))
    assert targets.write == ("docs/design-system.md",)
    check_write_scope(
        GitTree(repo=repo, commit=head),
        GitTree(repo=repo, commit=head),
        targets,
    )
    assert git(repo, "cat-file", "blob", f"{head}:{name}") == original
    assert (repo / name).read_bytes() == original


def test_no_targets_still_refuses_all_tree_changes(tmp_path: Path):
    before_repo, before = init_repo(tmp_path / "before", {"src/a.ts": b"original\n"})
    after_repo, _ = init_repo(tmp_path / "after", {"src/a.ts": b"changed\n"})
    after = git(after_repo, "rev-parse", "HEAD").decode().strip()
    with pytest.raises(CurrentStateError) as error:
        check_write_scope(
            GitTree(repo=before_repo, commit=before),
            GitTree(repo=after_repo, commit=after),
            Targets(
                write=(),
                existing=("docs/architecture/current-state.md", "docs/design-system.md"),
                code="documents_exist",
            ),
        )
    assert error.value.code == "out_of_scope"


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("## Facts\n\nThe application has two screens.\n", "citation_missing"),
        ("## Facts\n\n- URL https://example.test/a.ts:1 is shown.\n", "citation_missing"),
        ("## Facts\n\n- `[src/a.ts:1]` is code.\n", "citation_missing"),
        ("## Facts\n\n- Claim. [src/missing.ts:1]\n", "citation_path_missing"),
        ("## Facts\n\n- Claim. [src/a.ts:9]\n", "citation_line_out_of_range"),
        ("## Facts\n\n- Claim. [src/a.ts:3-1]\n", "citation_range_reversed"),
        ("## Facts\n\n- Claim. [../secret:1]\n", "citation_path_invalid"),
        ("## Facts\n\n- Claim. [src/a.ts:1@deadbeef]\n", "citation_commit_mismatch"),
    ],
)
def test_citation_refusals(tmp_path: Path, text: str, code: str):
    repo, head = init_repo(tmp_path, {"src/a.ts": b"one\ntwo\nthree\n"})
    with pytest.raises(CurrentStateError) as error:
        check_citations(text, repo, head)
    assert error.value.code == code


def test_citations_ignore_code_blocks_markdown_links_and_proposals(tmp_path: Path):
    repo, head = init_repo(tmp_path, {"src/a.ts": b"one\n"})
    check_citations(
        "## Facts\n\n[reference](https://example.test)\n\n````\nNo citation\n````\n"
        "## Proposals\n\n- Prefer the shared component.\n",
        repo,
        head,
    )


@pytest.mark.parametrize(
    "text",
    [
        "The app has two screens.\n",
        "## Overview\n\nThe app has two screens.\n",
        "## Facts\n\n### Screens\n\nThe app has two screens.\n",
        "## Facts\n\n1. First. [src/a.ts:1]\n2. Second.\n",
        "| Part | Place |\n| --- | --- |\n| Button | [src/a.ts:1] |\n| Card | none |\n",
        "## Proposals\n\n- Use one.\n\n## Other\n\nThe app has two screens.\n",
        "### Proposals\n\n- Use one.\n\n## Proposal of the year\n\nTwo screens.\n",
    ],
)
def test_no_heading_or_layout_escapes_the_citation(tmp_path: Path, text: str):
    repo, head = init_repo(tmp_path, {"src/a.ts": b"one\n"})
    with pytest.raises(CurrentStateError) as error:
        check_citations(text, repo, head)
    assert error.value.code == "citation_missing"


def test_cited_table_and_nested_proposal_pass(tmp_path: Path):
    repo, head = init_repo(tmp_path, {"src/a.ts": b"one\n"})
    check_citations(
        "# State\n\n| Part | Place |\n|---|---|\n| Button | [src/a.ts:1] |\n\n"
        "## Đề xuất\n\n### Nút\n\nDùng một nút chung.\n",
        repo,
        head,
    )


def test_new_target_must_not_be_executable(tmp_path: Path):
    repo, before = init_repo(tmp_path, {"src/a.ts": b"one\n"})
    target = repo / "docs/design-system.md"
    target.parent.mkdir()
    target.write_text("x\n")
    git(repo, "add", "--all")
    git(repo, "update-index", "--chmod=+x", "docs/design-system.md")
    git(repo, "-c", "core.hooksPath=/dev/null", "commit", "-qm", "exec")
    after = git(repo, "rev-parse", "HEAD").decode().strip()
    with pytest.raises(CurrentStateError) as error:
        check_write_scope(
            GitTree(repo=repo, commit=before),
            GitTree(repo=repo, commit=after),
            Targets(write=("docs/design-system.md",), existing=()),
        )
    assert error.value.code == "mode_changed"


def test_each_fact_list_item_needs_its_own_citation(tmp_path: Path):
    repo, head = init_repo(tmp_path, {"src/a.ts": b"one\n"})
    with pytest.raises(CurrentStateError) as error:
        check_citations("## Facts\n\n- First. [src/a.ts:1]\n- Second.\n", repo, head)
    assert error.value.code == "citation_missing"


def test_citations_reject_binary_blob(tmp_path: Path):
    repo, head = init_repo(tmp_path, {"src/a.bin": b"\x00\xff"})
    with pytest.raises(CurrentStateError) as error:
        check_citations("## Facts\n\n- Binary. [src/a.bin:1]\n", repo, head)
    assert error.value.code == "citation_binary"


def test_variants_require_two_places_and_a_proposal():
    check_variants("## Same behavior in several ways\n\n- src/a.ts and src/b.ts; propose `Button`.\n")
    for text in (
        "## Same behavior in several ways\n\n- only src/a.ts; propose `Button`.\n",
        "## Same behavior in several ways\n\n- src/a.ts and src/b.ts.\n",
    ):
        with pytest.raises(CurrentStateError):
            check_variants(text)
