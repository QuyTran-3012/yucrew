import os
import subprocess
from unittest.mock import patch

import pytest

with patch.dict(os.environ, {"YUCREW_GRAPH_TEST_IMAGE": "test-image"}):
    from tests.runtime import graph_audit


def test_timeout_removes_only_the_named_audit_container() -> None:
    with patch.object(
        graph_audit.subprocess, "run", side_effect=[subprocess.TimeoutExpired("docker", 570), None]
    ) as run:
        with pytest.raises(subprocess.TimeoutExpired):
            graph_audit.main()
    initial = run.call_args_list[0].args[0]
    assert run.call_args_list[1].args[0] == ["docker", "rm", "-f", initial[initial.index("--name") + 1]]


def test_control_requires_network_and_child_events() -> None:
    with pytest.raises(RuntimeError, match="audit_control_failed"):
        graph_audit.verify_control([])
    events = [
        {"event": value}
        for value in (
            "socket.connect",
            "socket.getaddrinfo",
            "subprocess.Popen",
            "os.exec",
            "open_write_outside",
            "hook_loaded",
            "hook_loaded",
        )
    ]
    graph_audit.verify_control(events)
