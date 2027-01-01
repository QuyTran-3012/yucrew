import os
import socket
import tempfile
from pathlib import Path
from uuid import uuid4

import pytest

from aegisflow.evaluation import code_map_repository, code_map_runner, code_map_worker
from aegisflow.runtime.docker import Docker


def test_trial_prints_exception_type_and_masks_secret_message(capsys):
    from aegisflow.evaluation.code_map_trial import run_schedule, schedule

    marker = "sk-ant-api03-" + "z" * 80

    def crash(_):
        raise RuntimeError("broker_unavailable\n" + marker)

    runs = run_schedule(schedule(3), expect_per_run=1, max_tokens=12, execute=crash)
    captured = capsys.readouterr()
    assert "RuntimeError" in captured.err and "broker_unavailable" in captured.err
    assert marker not in captured.err
    assert len(runs) == 1 and runs[0].cut_off


def test_unreadable_revision_has_named_error_before_export(tmp_path):
    with pytest.raises(ValueError, match="^measurement_source_revision_unavailable$"):
        code_map_repository.export_repository(tmp_path, tmp_path.parent / ("export-" + uuid4().hex))


def test_explicit_source_checked_before_output_or_executor(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("YUCREW_GRAPH_IMAGE", "sha256:" + "a" * 64)
    output = tmp_path / "output"
    assert (
        code_map_runner.main(
            [
                "--runs",
                "3",
                "--expect-per-run",
                "1",
                "--max-tokens",
                "12",
                "--out",
                str(output),
                "--source-repository",
                str(tmp_path),
                "--dry-run",
            ]
        )
        == 2
    )
    assert "measurement_source_revision_unavailable" in capsys.readouterr().err
    assert not output.exists()


def test_source_option_is_forwarded_separately_from_installed_configuration(tmp_path, monkeypatch):
    from aegisflow.evaluation.code_map_trial import Run

    source = tmp_path / "source"
    source.mkdir()
    validated, calls = [], []
    monkeypatch.setenv("YUCREW_GRAPH_IMAGE", "sha256:" + "a" * 64)
    monkeypatch.setattr(code_map_runner, "validate_source_repository", validated.append)

    def execute(slot, **kwargs):
        calls.append(kwargs)
        return Run(task=slot.task, arm=slot.arm, input_tokens=1, output_tokens=0)

    monkeypatch.setattr(code_map_worker, "execute", execute)
    assert (
        code_map_runner.main(
            [
                "--runs",
                "3",
                "--expect-per-run",
                "1",
                "--max-tokens",
                "12",
                "--out",
                str(tmp_path / "output"),
                "--source-repository",
                str(source),
                "--dry-run",
            ]
        )
        == 0
    )
    assert validated == [source]
    assert len(calls) == 12
    assert all(call["source_repository"] == source and call["root"] != source for call in calls)


def test_long_tmpdir_does_not_reach_nested_stage_socket(tmp_path, monkeypatch):
    long = tmp_path / ("long-" * 35)
    long.mkdir()
    monkeypatch.setenv("TMPDIR", str(long))
    monkeypatch.setattr(tempfile, "tempdir", str(long))
    with code_map_worker.measurement_temporary_directory() as folder:
        assert Path(folder).parent == Path("/tmp")
        with tempfile.TemporaryDirectory(prefix="aegisflow-stage-") as stage:
            path = Path(stage) / "data/runtime" / ("a" * 16) / "run/broker.sock"
            assert len(os.fsencode(path)) <= 100
            path.parent.mkdir(parents=True)
            with socket.socket(socket.AF_UNIX) as server:
                server.bind(str(path))
    assert os.environ["TMPDIR"] == tempfile.tempdir == str(long)


def test_long_real_data_path_refused_before_database_or_model(tmp_path, monkeypatch):
    from aegisflow.evaluation.code_map_trial import Slot
    from aegisflow.settings import Settings

    monkeypatch.setattr(code_map_worker, "validate_source_repository", lambda _: None)
    base = Settings(database_url="unused", data_dir=tmp_path / ("long-" * 30))
    with pytest.raises(ValueError, match="^measurement_temporary_path_unsafe$"):
        code_map_worker.execute(
            Slot(task="task-1", arm="off", round=1),
            root=tmp_path,
            scratch_url="unused",
            base=base,
            dry_run=False,
            cli="claude",
        )


def test_cleanup_refuses_ambiguous_run_before_body(monkeypatch):
    monkeypatch.setattr(Docker, "owned", lambda *args, **kwargs: ("existing",))
    with pytest.raises(ValueError, match="^measurement_cleanup_unsafe$"):
        with code_map_worker.measurement_docker():
            pytest.fail("must stop before any model or cleanup")


def test_cleanup_refuses_unavailable_docker_before_body(monkeypatch):
    from aegisflow.runtime.docker import DockerError

    def unavailable(*args, **kwargs):
        raise DockerError("docker_unavailable")

    monkeypatch.setattr(Docker, "owned", unavailable)
    with pytest.raises(ValueError, match="^measurement_cleanup_unsafe$"):
        with code_map_worker.measurement_docker():
            pytest.fail("must stop before any model or cleanup")


def test_docker_cleanup_preserves_other_resources_with_same_install():
    image = os.environ["YUCREW_GRAPH_TEST_IMAGE"]
    install = "measure-test-" + uuid4().hex
    owner = Docker(install)
    created = []
    try:
        for kind in ("container", "volume", "network"):
            args = ("create", image, "true") if kind == "container" else (kind, "create")
            name = "measure-test-" + uuid4().hex
            args = args if kind == "container" else (*args, *owner.labels(), name)
            created.append((kind, owner.run(*args).stdout.decode().strip()))
        with code_map_worker.measurement_docker(install_id=install) as measurement:
            measured = []
            for kind in ("container", "volume", "network"):
                args = ("create", image, "true") if kind == "container" else (kind, "create")
                name = "measure-test-" + uuid4().hex
                args = args if kind == "container" else (*args, *measurement.labels(), name)
                measured.append((kind, measurement.run(*args).stdout.decode().strip()))
        for kind, identifier in created:
            assert (identifier[:12] if kind == "network" else identifier) in owner.owned(kind)
        for kind, identifier in measured:
            assert (identifier[:12] if kind == "network" else identifier) not in owner.owned(kind)
    finally:
        for kind, identifier in created:
            args = ("rm", "-f", identifier) if kind == "container" else (kind, "rm", identifier)
            owner.run(*args)
