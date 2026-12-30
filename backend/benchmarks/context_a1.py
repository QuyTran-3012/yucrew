"""Đo gói ngữ cảnh và mẫu compiler/projection, không gọi mạng hay model."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from aegisflow.context.pack import build_pack
from aegisflow.context.projection import DEFAULT_MANDATORY, ProjectionLimits, project_result
from aegisflow.context.source_tree import SourceTree


def _commit(repository: Path, value: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repository), "rev-parse", "--verify", f"{value}^{{commit}}"],
        check=True,
        capture_output=True,
        text=True,
        env={"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"},
        timeout=10,
    )
    return result.stdout.strip()


def _compiler_tests(root: Path):
    path = root / "backend/tests/context/test_compiler.py"
    spec = importlib.util.spec_from_file_location("context_compiler_fixture", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("compiler_test_fixture_unavailable")
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(root / "backend"))
    spec.loader.exec_module(module)
    return module


def _common_prefix(left: bytes, right: bytes) -> int:
    size = min(len(left), len(right))
    index = 0
    while index < size and left[index] == right[index]:
        index += 1
    return index


def _prompt_rows(root: Path) -> tuple[list[tuple[str, int]], float]:
    fixture = _compiler_tests(root)
    registry, *_ = fixture.full_input()
    rows: list[tuple[str, int]] = []
    for stage_id, stage in registry.stages.items():
        if stage.kind != "llm":
            continue
        packet = fixture.compile_full(stage_id)
        rows.append((stage_id, packet.estimated_tokens))
    first = fixture.compile_full("implement")
    _, manifest, sources, inputs = fixture.full_input()
    second = fixture.compile_prompt(
        manifest,
        sources,
        inputs.model_copy(update={"task": fixture.task("TASK-1"), "dependency_handoffs": {}}),
        window_tokens=100_000,
    )
    left, right = first.text.encode(), second.text.encode()
    shared = _common_prefix(left, right)
    denominator = min(len(left), len(right))
    return rows, (100 * shared / denominator if denominator else 0.0)


def _projection_rows() -> list[tuple[str, int, int, int, int]]:
    samples = (
        (
            "middle-error-and-total",
            b"normal line\n" * 210_000 + b"ERROR middle\n42 passed\n" + b"normal line\n" * 210_000,
        ),
        ("many-error-lines", b"error\n" * 100_000),
    )
    rows = []
    for name, raw in samples:
        result = project_result(raw, 1, ProjectionLimits(), DEFAULT_MANDATORY)
        raw_tokens = (len(raw) + 2) // 3
        projected = len(result.text.encode())
        projected_tokens = (projected + 2) // 3
        rows.append((name, len(raw), projected, raw_tokens, projected_tokens))
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path)
    parser.add_argument("--commit", default="HEAD")
    args = parser.parse_args()
    repository = args.repository.resolve()
    commit = _commit(repository, args.commit)
    tree = SourceTree(repository, commit)
    started = time.perf_counter()
    pack = build_pack(tree, hashlib.sha256(b"context-a1-config").hexdigest())
    pack_ms = (time.perf_counter() - started) * 1000
    prompts, shared = _prompt_rows(Path(__file__).resolve().parents[2])

    print(f"date\t{datetime.now(UTC).date().isoformat()}")
    print(f"commit\t{commit}")
    print(f"pack\t{pack_ms:.2f} ms\t{pack.size_bytes} bytes")
    print("llm-stage\testimated tokens (compiler test sample)")
    for stage_id, tokens in prompts:
        print(f"{stage_id}\t{tokens}")
    print(f"common-prefix\t{shared:.2f}% (two implement tasks, byte prefix)")
    print("projection sample\traw bytes\tprojected bytes\traw est. tokens\tprojected est. tokens")
    for row in _projection_rows():
        print("\t".join(map(str, row)))
    print("note\tpack time/size and projection bytes are measured; token values use byte/3 estimate")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
