"""Nhận diện mã từ cây commit, dùng chung cho API và worker."""

from pathlib import Path, PurePosixPath

from sqlalchemy import Connection, Row, select

from aegisflow.context.source_tree import SourceRejected, SourceTree
from aegisflow.db import tables as t
from aegisflow.runtime.code_graph import _indexable


def has_code(clone: Path, commit: str) -> bool:
    config_names = {
        "setup.py",
        "conftest.py",
        "vite.config.ts",
        "vite.config.js",
        "next.config.js",
        "next.config.mjs",
        "next.config.ts",
        "eslint.config.js",
        "eslint.config.mjs",
        "postcss.config.js",
        "tailwind.config.js",
        "tailwind.config.ts",
        "webpack.config.js",
        "babel.config.js",
        "jest.config.js",
        "vitest.config.ts",
    }
    for entry in SourceTree(clone, commit).paths():
        path = PurePosixPath(entry.path.lower())
        if (
            entry.kind == "file"
            and not ({".github", ".gitlab", ".circleci", ".ci", "ci", ".buildkite"} & set(path.parts))
            and path.name not in config_names
            and ".config." not in path.name
            and path.stem not in {"config", "settings"}
            and path.suffix
            not in {".gradle", ".hcl", ".tf", ".tfvars", ".csproj", ".fsproj", ".sln", ".slnx", ".vbproj"}
            and (_indexable(entry.path) or path.suffix in {".html", ".css"})
        ):
            return True
    return False


def known_has_code(clone_path: str | None, commit: str | None, data_dir: Path | None) -> bool | None:
    if not clone_path or not commit or data_dir is None:
        return None
    path = Path(clone_path)
    if not path.is_absolute():
        root = data_dir.resolve()
        path = (root / path).resolve()
        if not path.is_relative_to(root):
            return None
    if not path.is_dir():
        return None
    try:
        return has_code(path, commit)
    except (SourceRejected, OSError, ValueError):
        return None


def pinned_has_code(conn: Connection, request: Row, data_dir: Path | None) -> bool | None:
    binding = conn.execute(
        select(t.repository_binding.c.clone_path, t.repository_binding.c.status)
        .where(
            t.repository_binding.c.project_id == request.project_id,
            t.repository_binding.c.archived_at.is_(None),
        )
        .limit(1)
    ).first()
    return known_has_code(
        binding.clone_path if binding and binding.status not in ("archived", "disabled") else None,
        request.base_sha,
        data_dir,
    )


def refusal(workflow: str, choice: str, code_present: bool | None, *, generated: bool = False) -> str | None:
    if code_present is not False or generated:
        return None
    if workflow in ("bugfix", "small-change"):
        return "empty_repository_use_feature"
    if workflow in ("feature", "ui-feature", "refactor") and choice == "skip":
        return "design_skip_requires_code"
    return None
