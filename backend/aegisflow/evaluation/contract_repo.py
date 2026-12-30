"""Dựng cây Git tạm từ fixture của ca kiểm."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from aegisflow.delivery.git import apply_patch, run_git
from aegisflow.evaluation.cases import CaseVersion, _read


@contextmanager
def fixture_trees(case: CaseVersion, prefix: str, patch: bytes) -> Iterator[tuple[Path, str, str]]:
    with TemporaryDirectory() as directory:
        repo = Path(directory)
        run_git(repo, "init", "-q")
        for fixture in case.case.fixtures:
            if fixture.startswith("inputs/base/"):
                relative = fixture.removeprefix("inputs/base/")
                content = _read(case.root, f"{prefix}/{fixture}")
                path = repo / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
        run_git(repo, "add", "--all")
        base = run_git(repo, "write-tree").decode("ascii").strip()
        tree = apply_patch(repo, base, patch)
        yield repo, base, tree
