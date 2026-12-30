"""Các kịch bản đo thao tác thật của runner."""

import tempfile
import time
from pathlib import Path

from aegisflow.runtime.baseline import Sample, SampleSet, measure
from aegisflow.runtime.diff import compute_diff
from aegisflow.runtime.spool import SpoolHeader, SpoolWriter, replay


def replay_scenario(path: Path, *, quick: bool) -> Sample:
    size = 65536 if quick else 64 * 1024 * 1024
    writer = SpoolWriter(path, SpoolHeader("a", 1, 1, "c"), max_bytes=size * 2)
    for _ in range(size // 65536):
        writer.append("stdout", b"x" * 65536)
    start = time.perf_counter()
    result = replay(path, 0)
    elapsed = time.perf_counter() - start
    count = sum(len(frame.payload) for frame in result.frames if frame.kind == "stdout")
    return Sample(seconds=elapsed, bytes=count)


def scan_scenario(path: Path, *, quick: bool) -> Sample:
    before, after = path / "before", path / "after"
    before.mkdir()
    after.mkdir()
    count, changed = (30, 3) if quick else (20000, 50)
    for i in range(count):
        name = f"{i:05}.txt"
        (before / name).write_bytes(b"a" * 2048)
        (after / name).write_bytes((b"b" if i < changed else b"a") * 2048)
    start = time.perf_counter()
    result = compute_diff(before, after, allowed_files=("**",))
    elapsed = time.perf_counter() - start
    return Sample(seconds=elapsed, changed_files=len(result.changed_files), includes=("git",))


def run_scenarios(names: list[str] | None, repetitions: int, *, quick: bool) -> tuple[SampleSet, ...]:
    names = names or ["drain", "startup", "stop", "replay", "scan"]
    result = []
    for name in names:
        if name == "drain":
            groups = []
            for scenario in ("drain_200", "drain_65536"):
                from aegisflow.runtime.baseline_container import container_scenario

                def drain(scenario: str = scenario) -> Sample:
                    with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
                        return container_scenario(Path(directory) / "case", scenario, quick=quick)

                group = measure(scenario, repetitions, drain)
                result.append(group)
                groups.append(group)
            result.append(
                groups[0].model_copy(
                    update={
                        "scenario": "rss",
                        "warm": tuple(sample for group in groups for sample in group.warm),
                    }
                )
            )
            continue

        def run(name: str = name) -> Sample:
            with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
                root = Path(directory)
                if name in ("startup", "stop"):
                    from aegisflow.runtime.baseline_container import container_scenario

                    return container_scenario(root / "case", name, quick=quick)
                if name == "replay":
                    return replay_scenario(root / "spool", quick=quick)
                return scan_scenario(root, quick=quick)

        result.append(measure(name, repetitions, run))
    return tuple(result)
