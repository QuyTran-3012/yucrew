"""Thống kê phép đo runner và quyết định theo ngưỡng định trước."""

import argparse
import math
import os
import platform
import subprocess
from collections.abc import Callable
from pathlib import Path

from aegisflow.contracts.base import Contract


class Sample(Contract):
    seconds: float | None = None
    bytes: int | None = None
    peak_rss: int | None = None
    changed_files: int | None = None
    code: str | None = None
    includes: tuple[str, ...] = ()


class SampleSet(Contract):
    scenario: str
    cold: Sample
    warm: tuple[Sample, ...]
    p50: float | None
    p95: float | None


def measure(scenario: str, repetitions: int, run: Callable[[], Sample]) -> SampleSet:
    if repetitions < 1:
        raise ValueError("invalid_repetitions")
    samples = []
    for _ in range(repetitions):
        try:
            samples.append(run())
        except Exception as error:
            samples.append(Sample(code=type(error).__name__))
    warm = tuple(samples[1:])
    values = sorted(s.seconds for s in warm if s.seconds is not None and s.code is None)

    def percentile(p: float) -> float | None:
        return values[math.ceil(p * len(values)) - 1] if len(values) >= 10 else None

    return SampleSet(scenario=scenario, cold=samples[0], warm=warm, p50=percentile(0.5), p95=percentile(0.95))


class Environment(Contract):
    os: str
    kernel: str
    cpu: str | None
    cores: int | None
    python: str
    docker: str | None
    commit: str | None
    load_before: float | None
    load_after: float | None
    free_memory: int | None


class RunReport(Contract):
    quick: bool
    environment: Environment
    samples: tuple[SampleSet, ...]


class Decision(Contract):
    result: str
    reasons: tuple[str, ...] = ()
    bottlenecks: tuple[str, ...] = ()


# Đơn vị: giây, byte/giây, byte.
THRESHOLDS = {
    "drain_200": ("throughput", 5_000_000),
    "drain_65536": ("throughput", 5_000_000),
    "rss": ("above", 256_000_000),
    "startup": ("above", 1.0),
    "stop": ("above", 2.0),
    "replay": ("above", 5.0),
    "scan": ("above", 10.0),
}


def decide(runs: tuple[RunReport, ...]) -> Decision:
    reasons = set()
    if len(runs) < 3:
        reasons.add("fewer_than_three_runs")
    if any(r.quick for r in runs):
        reasons.add("quick_run")
    if any(s.code is not None for r in runs for group in r.samples for s in (group.cold, *group.warm)):
        reasons.add("failed_samples")
    if any(
        r.environment.cores is None
        or r.environment.load_before is None
        or r.environment.load_before > r.environment.cores / 2
        for r in runs
    ):
        reasons.add("load")
    if len({r.environment.commit for r in runs}) != 1 or any(r.environment.commit is None for r in runs):
        reasons.add("different_commit")
    machines = {
        (r.environment.os, r.environment.kernel, r.environment.cpu, r.environment.cores) for r in runs
    }
    if len(machines) != 1 or any(r.environment.cpu is None for r in runs):
        reasons.add("different_machine")
    exceeded: dict[str, list[bool]] = {name: [] for name in THRESHOLDS}
    for run in runs:
        groups = {s.scenario: s for s in run.samples}
        for name, (kind, threshold) in THRESHOLDS.items():
            group = groups.get(name)
            value = None
            if group is not None and len(group.warm) >= 10 and all(s.code is None for s in group.warm):
                if kind == "throughput":
                    rates = sorted(
                        s.bytes / s.seconds
                        for s in group.warm
                        if s.bytes is not None and s.seconds is not None and s.seconds > 0
                    )
                    if len(rates) == len(group.warm):
                        value = rates[math.ceil(0.5 * len(rates)) - 1]
                elif name == "rss":
                    rss = [s.peak_rss for s in group.warm if s.peak_rss is not None]
                    if len(rss) == len(group.warm):
                        value = max(rss)
                else:
                    value = group.p95
            if value is None:
                reasons.add("too_few_samples")
            else:
                over = value < threshold if kind == "throughput" else value > threshold
                if over and group is not None and any(s.includes for s in group.warm):
                    reasons.add("mixed_time")
                    exceeded[name].append(False)
                else:
                    exceeded[name].append(over)
    bottlenecks = tuple(
        name for name, values in exceeded.items() if len(values) == len(runs) and values and all(values)
    )
    if any(any(v) and not all(v) for v in exceeded.values()):
        reasons.add("unstable")
    if reasons:
        return Decision(result="inconclusive", reasons=tuple(sorted(reasons)))
    return Decision(result="bottleneck" if bottlenecks else "no_bottleneck", bottlenecks=bottlenecks)


def _command(*args: str) -> str | None:
    try:
        env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")
        result = subprocess.run(args, capture_output=True, timeout=5, env=env, check=True)
        return result.stdout.decode("utf-8", "replace").strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def environment() -> Environment:
    cpu = None
    memory = None
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                cpu = line.split(":", 1)[1].strip()
                break
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                memory = int(line.split()[1]) * 1024
                break
    except OSError:
        pass
    try:
        load = os.getloadavg()[0]
    except OSError:
        load = None
    return Environment(
        os=platform.system(),
        kernel=platform.release(),
        cpu=cpu,
        cores=os.cpu_count(),
        python=platform.python_version(),
        docker=_command("docker", "--version"),
        commit=_command("git", "-c", "core.hooksPath=/dev/null", "rev-parse", "HEAD"),
        load_before=load,
        load_after=load,
        free_memory=memory,
    )


def main() -> None:
    from aegisflow.runtime.baseline_run import run_scenarios

    parser = argparse.ArgumentParser()
    parser.add_argument("--quick", action="store_true")
    parser.add_argument("--scenario", action="append", choices=("drain", "startup", "stop", "replay", "scan"))
    parser.add_argument("--repetitions", type=int, default=20)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--decide", nargs="+", type=Path)
    args = parser.parse_args()
    if args.decide:
        runs = tuple(RunReport.model_validate_json(path.read_text()) for path in args.decide)
        for run in runs:
            for s in run.samples:
                kind, threshold = THRESHOLDS.get(s.scenario, ("unknown", None))
                rates = [x.bytes / x.seconds for x in s.warm if x.bytes is not None and x.seconds]
                rss = [x.peak_rss for x in s.warm if x.peak_rss is not None]
                metric = (
                    sorted(rates)[(len(rates) - 1) // 2]
                    if kind == "throughput" and rates
                    else (max(rss) if s.scenario == "rss" and rss else None)
                )
                print(f"{s.scenario} p50={s.p50} p95={s.p95} {kind}={metric} threshold={threshold}")
        print(decide(runs).model_dump_json())
        return
    if args.out is None:
        parser.error("--out required")
    before = environment()
    samples = run_scenarios(args.scenario, 3 if args.quick else args.repetitions, quick=args.quick)
    after = environment()
    report = RunReport(
        quick=args.quick,
        environment=before.model_copy(update={"load_after": after.load_before}),
        samples=tuple(SampleSet.model_validate(s.model_dump()) for s in samples),
    )
    args.out.write_text(report.model_dump_json(indent=2) + "\n")


if __name__ == "__main__":
    main()
