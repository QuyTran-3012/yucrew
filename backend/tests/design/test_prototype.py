from datetime import UTC, datetime
from pathlib import Path

import pytest

from aegisflow.contracts.artifacts import Prototype, PrototypeComponents
from aegisflow.delivery.git import GitFailed, diff_trees, run_git
from aegisflow.design.prototype import prototype_commit, prototype_problems
from aegisflow.design.ui_config import UiConfig


def git(repo: Path, *args: str, input: bytes | None = None) -> str:
    return run_git(repo, *args, input=input).decode().strip()


@pytest.fixture
def repo(tmp_path: Path) -> tuple[Path, str]:
    git(tmp_path, "init", "-q")
    (tmp_path / "existing").write_text("existing\n")
    (tmp_path / "out").write_text("rename in\n")
    (tmp_path / "src/preview").mkdir(parents=True)
    (tmp_path / "src/preview/inside").write_text("rename out\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "-c", "user.name=Test", "-c", "user.email=test@localhost", "commit", "-qm", "base")
    return tmp_path, git(tmp_path, "rev-parse", "HEAD")


def config(paths: tuple[str, ...] = ("src/preview/",)) -> UiConfig:
    return UiConfig.model_validate(
        {
            "build": ["build"],
            "start": ["start"],
            "port": 3000,
            "ready_path": "/",
            "locale": "en",
            "theme": "light",
            "timezone": "UTC",
            "now": "2026-12-24T00:00:00Z",
            "states": {},
            "preview_files": paths,
        }
    )


def prototype(*paths: str) -> Prototype:
    return Prototype(
        mode="static_html",
        preview_urls=(),
        states=(),
        components=PrototypeComponents(reused=(), created=()),
        preview_only_files=paths,
        changes=(),
        patch_sha256="a" * 64,
        snapshot_id="snapshot",
    )


def tree(repo: Path) -> str:
    git(repo, "add", "-A")
    return git(repo, "write-tree")


def test_preview_problems_and_rename_boundaries(repo: tuple[Path, str]) -> None:
    root, base = repo
    (root / "out").rename(root / "src/preview/new")
    (root / "src/preview/inside").rename(root / "outside")
    (root / "src/preview-old").mkdir()
    (root / "src/preview-old/x").write_text("x")
    (root / "config/ui").mkdir(parents=True)
    (root / "config/ui/repo.yaml").write_text("x")
    (root / "package.json").write_text("x")
    result = prototype_problems(
        root,
        base,
        tree(root),
        prototype("existing", "src/preview/inside", "src/preview/missing", "src/preview-old/x"),
        config(),
    )
    assert result == tuple(
        sorted(
            (
                "preview_not_listed: existing",
                "preview_not_new: existing",
                "preview_not_changed: existing",
                "preview_not_new: src/preview/inside",
                "preview_not_changed: src/preview/missing",
                "preview_not_listed: src/preview-old/x",
                "preview_undeclared: src/preview/new",
                "protected_file: config/ui/repo.yaml",
                "protected_file: package.json",
            )
        )
    )


def test_clean_unicode_and_spaces(repo: tuple[Path, str]) -> None:
    root, base = repo
    name = "src/preview/giao diện.html"
    (root / name).write_text("hello")
    assert prototype_problems(root, base, tree(root), prototype(name), config()) == ()


def test_problem_limit_counts_remaining(repo: tuple[Path, str]) -> None:
    root, base = repo
    for i in range(55):
        (root / f"src/preview/{i:02}.html").write_text("x")
    result = prototype_problems(root, base, tree(root), prototype(), config())
    assert len(result) == 50
    assert result[-1] == "6 more"
    assert result[:-1] == tuple(f"preview_undeclared: src/preview/{i:02}.html" for i in range(49))


def test_commit_is_deterministic_and_kept_and_conflicts(repo: tuple[Path, str]) -> None:
    root, base = repo
    (root / "src/preview/new").write_text("new\n")
    changed = tree(root)
    patch = diff_trees(root, base, changed)
    at = datetime(2026, 12, 24, tzinfo=UTC)
    first = prototype_commit(root, base, patch, request_id="request", at=at)
    assert first == prototype_commit(root, base, patch, request_id="request", at=at)
    assert first[1] == changed
    assert git(root, "rev-parse", "refs/aegisflow/request/prototype") == first[0]
    with pytest.raises(GitFailed) as error:
        prototype_commit(root, base, b"not a patch", request_id="request", at=at)
    assert error.value.code == "patch_conflict"


def test_symlink_is_protected(repo: tuple[Path, str]) -> None:
    root, base = repo
    (root / "src/preview/link").symlink_to("/etc/passwd")
    result = prototype_problems(root, base, tree(root), prototype("src/preview/link"), config())
    assert result == ("protected_file: src/preview/link",)
