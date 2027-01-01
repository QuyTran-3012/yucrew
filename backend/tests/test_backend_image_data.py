"""Inventory of repository data consumed by the installed backend."""

import fnmatch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# Keep this inventory in sync with runtime readers, including dynamically enumerated files.
RUNTIME_DATA = (
    "backend/aegisflow",
    "backend/pyproject.toml",
    "workflows",
    "config",
    "prompts/stages",
    "skills/builtin",
    "library",
    "deploy/runtime",
    "deploy/vendor",
    "evals/index.yaml",
    "evals/release",
    "evals/cases",
    "evals/oracles",
    "evals/rubrics",
    "evals/retrieval",
    "tools/library/python_tools.py",
    "tools/library/loader.mjs",
)


def included(path: str, rules: list[str]) -> bool:
    # Docker patterns match a path or any ancestor, in order; ** spans directories.
    parts = path.split("/")
    candidates = ["/".join(parts[:i]) for i in range(1, len(parts) + 1)]
    result = True
    for rule in rules:
        rule = rule.strip()
        if not rule or rule.startswith("#"):
            continue
        negate = rule.startswith("!")
        pattern = rule.lstrip("!").strip("/")
        if any(fnmatch.fnmatchcase(candidate, pattern) for candidate in candidates):
            result = negate
    return result


def test_runtime_repository_data_is_in_build_context_and_image():
    rules = (ROOT / ".dockerignore").read_text().splitlines()
    dockerfile = (ROOT / "deploy/images/backend.Dockerfile").read_text().split("FROM backend AS certify")[0]
    copies = []
    for line in dockerfile.splitlines():
        words = line.split()
        if len(words) >= 3 and words[0] == "COPY" and not words[1].startswith("--"):
            for source in words[1:-1]:
                destination = words[-1].rstrip("/")
                if words[-1].endswith("/"):
                    destination += "/" + Path(source).name
                copies.append((source.rstrip("/"), destination))
    missing_context = []
    missing_image = []
    for entry in RUNTIME_DATA:
        path = ROOT / entry
        assert path.exists(), entry
        files = [p for p in path.rglob("*") if p.is_file()] if path.is_dir() else [path]
        for file in files:
            relative = file.relative_to(ROOT).as_posix()
            if "__pycache__" in file.parts or relative.startswith("backend/aegisflow/testing/"):
                continue
            if not included(relative, rules):
                missing_context.append(relative)
            if not any(
                (relative == source or relative.startswith(source + "/")) and source == destination
                for source, destination in copies
            ):
                missing_image.append(relative)
    assert not missing_context, f"Excluded from build context: {missing_context}"
    assert not missing_image, f"Missing from image: {missing_image}"
