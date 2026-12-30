import pytest

from aegisflow.runtime.baseline import Sample, measure
from aegisflow.runtime.baseline_run import replay_scenario, scan_scenario


def test_cold_percentiles_and_failure():
    values = iter(range(11))
    result = measure("replay", 11, lambda: Sample(seconds=float(next(values))))
    assert result.cold.seconds == 0
    assert result.p50 == 5
    assert result.p95 == 10
    failed = measure("replay", 2, lambda: Sample(code="failed"))
    assert failed.cold.code == "failed"
    assert failed.warm[0].code == "failed"
    assert failed.p50 is None


def test_replay_and_scan_do_real_work(tmp_path):
    replayed = replay_scenario(tmp_path / "spool", quick=True)
    assert replayed.bytes == 65536
    scan = scan_scenario(tmp_path, quick=True)
    assert scan.changed_files == 3


def test_decision_rejects_quick_failures_and_unstable():
    from aegisflow.runtime.baseline import THRESHOLDS, Environment, RunReport, decide

    env = Environment(
        os="Linux",
        kernel="k",
        cpu="cpu",
        cores=8,
        python="3",
        docker=None,
        commit="revision",
        load_before=1,
        load_after=1,
        free_memory=None,
    )

    def report(*, quick=False, high=False):
        groups = []
        for name, (kind, threshold) in THRESHOLDS.items():
            sample = Sample(
                seconds=(
                    threshold * 2 if high and name == "startup" else 1 if kind == "throughput" else threshold
                ),
                bytes=int(threshold * 2) if kind == "throughput" else None,
                peak_rss=int(threshold) if name == "rss" else None,
            )
            groups.append(measure(name, 11, lambda sample=sample: sample))
        return RunReport(quick=quick, environment=env, samples=tuple(groups))

    normal = report()
    assert decide((normal, normal, normal)).result == "no_bottleneck"
    assert decide((report(high=True),) * 3).bottlenecks == ("startup",)
    assert "unstable" in decide((normal, normal, report(high=True))).reasons
    assert "quick_run" in decide((normal, normal, report(quick=True))).reasons
    assert "fewer_than_three_runs" in decide((normal,)).reasons
    bad = normal.model_copy(update={"samples": (measure("replay", 2, lambda: Sample(code="failure")),)})
    decision = decide((normal, normal, bad))
    assert "failed_samples" in decision.reasons and "too_few_samples" in decision.reasons
    busy = normal.model_copy(update={"environment": env.model_copy(update={"load_before": 5})})
    assert "load" in decide((normal, normal, busy)).reasons
    other = normal.model_copy(
        update={"environment": env.model_copy(update={"commit": "other", "cpu": "other"})}
    )
    assert {"different_commit", "different_machine"} <= set(decide((normal, normal, other)).reasons)


def test_mixed_time_is_upper_bound():
    from aegisflow.runtime.baseline import THRESHOLDS, Environment, RunReport, decide

    env = Environment(
        os="Linux",
        kernel="k",
        cpu="c",
        cores=8,
        python="3",
        docker=None,
        commit="r",
        load_before=1,
        load_after=1,
        free_memory=None,
    )

    def report(high):
        groups = []
        for name, (kind, threshold) in THRESHOLDS.items():
            sample = Sample(
                seconds=(
                    threshold * 2 if high and name == "scan" else 1 if kind == "throughput" else threshold
                ),
                bytes=int(threshold * 2) if kind == "throughput" else None,
                peak_rss=int(threshold) if name == "rss" else None,
                includes=("git",) if name == "scan" else (),
            )
            groups.append(measure(name, 11, lambda sample=sample: sample))
        return RunReport(quick=False, environment=env, samples=tuple(groups))

    assert decide((report(False),) * 3).result == "no_bottleneck"
    decision = decide((report(True),) * 3)
    assert decision.result == "inconclusive"
    assert decision.reasons == ("mixed_time",)
    assert not decision.bottlenecks


@pytest.mark.parametrize(
    "name,size", [("drain_200", 200), ("drain_65536", 65536), ("startup", 0), ("stop", 0)]
)
def test_container_scenarios_clean_up(docker, name, size):
    import tempfile
    from pathlib import Path

    from aegisflow.runtime.baseline_container import container_scenario

    with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
        root = Path(directory)
        sample = container_scenario(root / name, name, quick=True, docker=docker)
        assert sample.code is None
        assert sample.seconds is not None and sample.seconds > 0
        assert sample.bytes == ((65536 // size) * size if size else 0) + 40
        if size:
            assert sample.peak_rss is not None
        assert not docker.owned("container")


def test_container_cli_failure_removes_container(docker, monkeypatch):
    import tempfile
    from pathlib import Path

    from aegisflow.runtime.baseline_container import container_scenario

    original = Path.write_text

    def fail_cli(path, data, *args, **kwargs):
        if path.name == "cli":
            data = "#!/usr/bin/env python3\nraise SystemExit(3)\n"
        return original(path, data, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", fail_cli)
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
        sample = container_scenario(Path(directory) / "case", "startup", quick=True, docker=docker)
        assert sample.code is not None
        assert not docker.owned("container")


def test_decide_command_reads_three_reports(tmp_path, monkeypatch, capsys):
    import sys

    from aegisflow.runtime.baseline import Environment, RunReport, main

    env = Environment(
        os="Linux",
        kernel="k",
        cpu="c",
        cores=8,
        python="3",
        docker=None,
        commit="r",
        load_before=1,
        load_after=1,
        free_memory=None,
    )
    sample = measure("startup", 11, lambda: Sample(seconds=0.5))
    report = RunReport(quick=False, environment=env, samples=(sample,))
    paths = []
    for i in range(3):
        path = tmp_path / str(i)
        path.write_text(report.model_dump_json())
        paths.append(str(path))
    monkeypatch.setattr(sys, "argv", ["baseline", "--decide", *paths])
    main()
    output = capsys.readouterr().out
    assert output.count("startup p50=0.5 p95=0.5") == 3
    assert "threshold=1.0" in output
    assert '"result":"inconclusive"' in output
