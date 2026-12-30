import os
import subprocess
import sys
from pathlib import Path

from sqlalchemy import func, select

from aegisflow.db import tables


def _run(url: str) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    environment["YUCREW_TEST_DATABASE_URL"] = url
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmarks.k03_latency",
            "--requests",
            "40",
            "--events",
            "200",
            "--samples",
            "3",
        ],
        cwd=Path(__file__).parents[2],
        env=environment,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_small_benchmark_prints_measurements_and_cleans_database(database_url, engine):
    result = _run(database_url)

    assert result.returncode == 0, result.stderr
    for name, target in (
        ("snapshot", "500 ms"),
        ("approval", "500 ms"),
        ("event", "2 s"),
        ("restore", "2 h"),
    ):
        line = next(line for line in result.stdout.splitlines() if line.startswith(f"{name}:"))
        assert f"target < {target}: pass" in line
    with engine.connect() as connection:
        for table in (tables.project, tables.request, tables.event, tables.repository_operation):
            assert connection.scalar(select(func.count()).select_from(table)) == 0


def test_benchmark_refuses_a_foreign_database_name(database_url):
    foreign = database_url.rsplit("/", 1)[0] + "/not_aegisflow_test"
    result = _run(foreign)

    assert result.returncode == 2
    assert result.stdout.strip() == "invalid_test_database"
