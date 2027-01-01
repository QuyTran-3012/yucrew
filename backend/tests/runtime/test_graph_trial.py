from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from unittest.mock import patch

with patch.dict(os.environ, {"YUCREW_GRAPH_TEST_IMAGE": "test-image"}):
    from tests.runtime import graph_trial


def test_trial_enforces_container_boundaries(tmp_path: Path) -> None:
    result = subprocess.CompletedProcess([], 0, stdout=json.dumps({"exit": 0}), stderr="")
    with patch.object(graph_trial.subprocess, "run", return_value=result) as execute:
        actual = graph_trial.run(tmp_path, "trial-volume", ["update", "/source"])
    command = execute.call_args.args[0]
    for option in ("--read-only", "--cap-drop", "--security-opt", "--pids-limit", "--memory", "--cpus"):
        assert option in command
    assert command[command.index("--network") + 1] == "none"
    assert command[command.index("--cpus") + 1] == "4"
    assert command[command.index("--memory") + 1] == "3g"
    assert command[command.index("--pids-limit") + 1] == "128"
    assert f"aegisflow.install={graph_trial.INSTALL}" in command
    assert "GRAPHIFY_OUT=/output/graphify-out" in command
    assert "no-new-privileges" in command
    assert f"type=bind,src={tmp_path},dst=/source,readonly" in command
    assert "type=volume,src=trial-volume,dst=/output" in command
    assert execute.call_args.kwargs["timeout"] < 600
    assert actual["exit"] == 0


def test_trial_timeout_removes_only_named_container(tmp_path: Path) -> None:
    with patch.object(
        graph_trial.subprocess, "run", side_effect=[subprocess.TimeoutExpired("docker", 570), None]
    ) as execute:
        result = graph_trial.run(tmp_path, "trial-volume", ["update", "/source"])
    first = execute.call_args_list[0].args[0]
    cleanup = execute.call_args_list[1].args[0]
    assert cleanup == ["docker", "rm", "-f", first[first.index("--name") + 1]]
    assert result["timeout"] is True


def test_trial_creates_only_a_labelled_volume() -> None:
    with patch.object(graph_trial.subprocess, "run") as execute:
        graph_trial.volume_create("trial-volume")
    execute.assert_called_once_with(
        ["docker", "volume", "create", "--label", f"aegisflow.install={graph_trial.INSTALL}", "trial-volume"],
        check=True,
        capture_output=True,
    )
