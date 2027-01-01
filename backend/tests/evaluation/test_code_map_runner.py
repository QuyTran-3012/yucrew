import os
from pathlib import Path

import pytest

from aegisflow.evaluation.code_map_repository import export_repository
from aegisflow.evaluation.code_map_runner import arm_settings, main
from aegisflow.evaluation.code_map_tasks import hidden_check, patch, task_text
from aegisflow.settings import Settings

ROOT = Path(__file__).resolve().parents[3]


def test_arms_change_only_map_prompt():
    base = Settings(database_url="unused", data_dir=Path("/tmp/measurement"))
    off, on = (arm_settings(base, arm) for arm in ("off", "on"))
    a, b = off.model_dump(), on.model_dump()
    assert a.pop("code_map_prompt") == "off"
    assert b.pop("code_map_prompt") == "on"
    assert a == b
    assert off.impact_check and on.impact_check


@pytest.mark.parametrize("task", ("task-1", "task-2"))
def test_hidden_tests_distinguish_complete_and_partial_without_entering_source(tmp_path, task):
    repo = tmp_path / "repository"
    export_repository(ROOT, repo)
    before = tuple(repo.rglob("*hidden*"))
    assert not hidden_check(repo, task, tmp_path / "baseline")
    patch(repo, task, complete=False)
    assert not hidden_check(repo, task, tmp_path / "partial")
    patch(repo, task, complete=True)
    assert hidden_check(repo, task, tmp_path / "complete")
    assert tuple(repo.rglob("*hidden*")) == before
    assert "hidden" not in task_text(task).lower()
    assert "ask_manager/schedule.py" not in task_text(task)
    assert "runtime.tsx" not in task_text(task)


def test_command_rejects_estimate_before_executor_or_output(tmp_path, capsys):
    assert (
        main(
            [
                "--runs",
                "3",
                "--expect-per-run",
                "100",
                "--max-tokens",
                "1199",
                "--out",
                str(tmp_path / "out"),
                "--dry-run",
            ]
        )
        == 2
    )
    captured = capsys.readouterr()
    assert "12" in captured.out and "1200" in captured.out
    assert "estimate_exceeds_limit" in captured.err
    assert not (tmp_path / "out").exists()


@pytest.mark.case("code-map-measurement")
@pytest.mark.parametrize("arm", ("off", "on"))
def test_dry_run_real_worker_task_one_both_arms(tmp_path, arm):
    from aegisflow.evaluation.code_map_trial import Slot
    from aegisflow.evaluation.code_map_worker import execute
    from tests.runtime.test_code_graph_docker import image_id

    base = Settings(database_url="unused", data_dir=tmp_path, execution="claude", graph_image=image_id())
    run = execute(
        Slot(task="task-1", arm=arm, round=1),
        root=ROOT,
        scratch_url=os.environ["YUCREW_TEST_DATABASE_URL"],
        base=base,
        dry_run=True,
        cli="claude",
    )
    assert run.verify == run.hidden_tests == "passed"
    assert run.rework_rounds is not None and run.rework_rounds <= 1
    assert run.files_read is not None and run.files_read >= 3
    assert run.code_map_calls is not None
    assert run.code_map_calls > 0 if arm == "on" else run.code_map_calls == 0
    assert run.map_tokens is not None
    assert run.map_tokens > 0 if arm == "on" else run.map_tokens == 0
    assert run.input_tokens is not None and run.input_tokens > 0
    assert run.output_tokens is not None and run.output_tokens > 0
    raw = run.model_dump_json()
    assert "/home/" not in raw and "@" not in raw and "prompt" not in raw


def test_model_metadata_cannot_leak_a_secret(tmp_path, monkeypatch, capsys):
    marker = "sk-ant-api03-" + "x" * 80
    base = Settings(
        database_url="unused",
        data_dir=Path("/tmp/measurement"),
        claude_model_strong=marker,
        execution="claude",
    )
    monkeypatch.setattr(Settings, "from_env", lambda _: base)
    assert (
        main(["--runs", "3", "--expect-per-run", "1", "--max-tokens", "12", "--out", str(tmp_path / "out")])
        == 2
    )
    captured = capsys.readouterr()
    assert marker not in captured.out + captured.err
    assert not (tmp_path / "out").exists()


def test_real_measurement_refuses_simulated_runtime(tmp_path, monkeypatch, capsys):
    base = Settings(database_url="unused", data_dir=Path("/tmp/measurement"))
    monkeypatch.setattr(Settings, "from_env", lambda _: base)
    assert (
        main(["--runs", "3", "--expect-per-run", "1", "--max-tokens", "12", "--out", str(tmp_path / "out")])
        == 2
    )
    assert "real_runtime_required" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


def test_hidden_checker_never_executes_repository_code(tmp_path):
    repo = tmp_path / "repository"
    export_repository(ROOT, repo)
    patch(repo, "task-1", complete=True)
    marker = tmp_path / "unexpected-run"
    path = repo / "backend/aegisflow/db/engine.py"
    source = path.read_text().replace(
        "    conn.execute(text(",
        f"    __import__('pathlib').Path({str(marker)!r}).write_text('executed')\n    conn.execute(text(",
    )
    path.write_text(source)
    assert not hidden_check(repo, "task-1", tmp_path / "hidden")
    assert not marker.exists()
