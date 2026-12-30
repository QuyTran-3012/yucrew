from subprocess import CompletedProcess

from aegisflow.ops.docker import OpsDocker


def test_ops_docker_uses_minimal_environment(monkeypatch):
    observed = {}

    def capture(argv, stdin, timeout, **kwargs):
        observed.update(kwargs)
        return CompletedProcess(argv, 0, b"", b""), False, False

    monkeypatch.setattr("aegisflow.runtime.docker.capture", capture)
    OpsDocker("install").run("ps")
    assert observed["minimal_env"] is True


def test_capture_omits_inherited_environment(monkeypatch):
    from aegisflow.runtime.docker import capture

    monkeypatch.setenv("YUCREW_TEST_PRIVATE", "present")
    result, _, _ = capture(
        ("python3", "-c", "import os; print('YUCREW_TEST_PRIVATE' in os.environ)"),
        None,
        5,
        minimal_env=True,
    )
    assert result.stdout == b"False\n"
