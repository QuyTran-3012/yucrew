import subprocess

import pytest

from aegisflow.runtime import docker


def labels_of(monkeypatch, *args: str) -> list[str]:
    seen: list[str] = []

    def capture(command, stdin, timeout):
        seen.extend(command)
        return subprocess.CompletedProcess(command, 0, b"", b""), False, False

    monkeypatch.setattr(docker, "capture", capture)
    docker.Docker("p-one").run("create", *args, "image")
    return [seen[i + 1] for i, value in enumerate(seen[:-1]) if value == "--label"]


def test_a_database_child_keeps_its_own_install_label(monkeypatch):
    labels = labels_of(monkeypatch, "--label", "aegisflow.install=p-one-db-7")
    assert [v for v in labels if v.startswith("aegisflow.install=")] == ["aegisflow.install=p-one-db-7"]


@pytest.mark.parametrize("other", ["p-two", "p-one-other", "p-two-db-7"])
def test_another_install_label_is_refused(monkeypatch, other):
    with pytest.raises(ValueError, match="Invalid install label"):
        labels_of(monkeypatch, "--label", f"aegisflow.install={other}")
