import json
from threading import Event

import pytest

from aegisflow.runtime.docker import Docker
from aegisflow.runtime.output import ToolOutput
from aegisflow.skills_import import community_runner as runner


class FakeNetwork:
    proxy_url = "http://proxy:3128"
    internal = "internal"

    def __init__(self, docker, identifier, allowlist, *, pool):
        self.allowlist = allowlist
        self.closed = False

    def start(self):
        return self

    def close(self):
        self.closed = True


class FakeBox:
    def __init__(self, output):
        self.output = output
        self.args = None
        self.closed = False

    def run(self, args, timeout_s, cwd):
        self.args = args
        assert timeout_s == 90
        assert cwd == "/tmp"
        return self.output

    def close(self):
        self.closed = True


def output(stdout="", *, exit_code: int | None = 0, timeout=False, truncated=False):
    return ToolOutput(exit_code=exit_code, stdout=stdout, stderr="", timed_out=timeout, truncated=truncated)


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (output("garbage"), "protocol"),
        (output("{}", truncated=True), "protocol"),
        (output(timeout=True, exit_code=None), "timeout"),
        (output("{}", exit_code=1), "protocol"),
    ],
)
def test_engine_failures_are_bounded(monkeypatch, tmp_path, result, expected):
    box = FakeBox(result)
    monkeypatch.setattr(runner, "RequestNetwork", FakeNetwork)
    monkeypatch.setattr(runner, "_box", lambda *args: box)
    assert runner.run(Docker("unit"), "candidate", "owner/repo", data_dir=tmp_path).code == expected
    assert box.closed


def test_hostile_topic_is_single_argument_and_source_failure_is_partial(monkeypatch, tmp_path):
    report = {
        "errors_by_source": {"reddit": "refused"},
        "items_by_source": {
            "hackernews": [{"title": "News", "url": "https://news.ycombinator.com/item?id=1"}],
            "github": [{"title": "Wrong", "url": "https://evil.example/"}],
        },
    }
    box = FakeBox(output(json.dumps(report)))
    monkeypatch.setattr(runner, "RequestNetwork", FakeNetwork)
    monkeypatch.setattr(runner, "_box", lambda *args: box)
    result = runner.run(Docker("unit"), '--";$(touch /tmp/no)', "owner/repo", data_dir=tmp_path)
    assert result.code == "ok" and len(result.items) == 1
    assert box.args is not None
    assert box.args[-2:] == ("--", '--";$(touch /tmp/no) owner/repo')
    assert "LAST30DAYS_CONFIG_DIR=" in box.args
    assert "--research-only" in box.args and "--no-browser-cookies" in box.args
    assert "--search=hackernews,github,reddit" in box.args
    assert "HTTPS_PROXY=http://proxy:3128" in box.args


def test_stopped_before_start_does_not_create_box(monkeypatch, tmp_path):
    stop = Event()
    stop.set()
    monkeypatch.setattr(runner, "RequestNetwork", lambda *a, **k: pytest.fail("network started"))
    assert runner.run(Docker("unit"), "candidate", "repo", stop=stop, data_dir=tmp_path).code == "stopped"


def test_stop_closes_running_box(monkeypatch, tmp_path):
    from threading import Thread

    started = Event()
    closed = Event()
    stop = Event()

    class WaitingBox(FakeBox):
        def run(self, args, timeout_s, cwd):
            started.set()
            assert closed.wait(5)
            return output(exit_code=1)

        def close(self):
            closed.set()

    box = WaitingBox(output())
    monkeypatch.setattr(runner, "RequestNetwork", FakeNetwork)
    monkeypatch.setattr(runner, "_box", lambda *args: box)
    values = []
    thread = Thread(
        target=lambda: values.append(
            runner.run(Docker("unit"), "candidate", "repo", stop=stop, data_dir=tmp_path)
        )
    )
    thread.start()
    assert started.wait(5)
    stop.set()
    thread.join(5)
    assert not thread.is_alive()
    assert values[0].code == "stopped"


def test_engine_copy_is_inside_shared_data_directory(tmp_path):
    source = runner.prepare_engine(tmp_path)
    assert source.is_relative_to(tmp_path)
    assert (source / "scripts/last30days.py").is_file()
    assert runner.prepare_engine(tmp_path) == source


def test_box_mounts_only_engine_copy_from_shared_directory(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from typing import cast

    from aegisflow.runtime.network import RequestNetwork

    class FakeDocker:
        def __init__(self):
            self.calls = []

        def labels(self, **kwargs):
            return ()

        def run(self, *args):
            self.calls.append(args)
            return SimpleNamespace(stdout=b"container")

        def owned(self, *args, **kwargs):
            return ("container",)

    docker = FakeDocker()
    monkeypatch.setattr(runner, "ensure_image", lambda _: "image")
    monkeypatch.setattr(runner, "Sandbox", lambda *args: args)
    runner._box(
        cast(Docker, docker), cast(RequestNetwork, SimpleNamespace(internal="network")), "id", tmp_path
    )
    mounts = [part for part in docker.calls[0] if part.startswith("type=bind,")]
    assert len(mounts) == 1
    mount = mounts[0]
    source = mount.split("src=", 1)[1].split(",", 1)[0]
    from pathlib import Path

    assert Path(source).is_relative_to(tmp_path)
    assert mount.endswith(",dst=/engine,readonly")
    assert (Path(source) / "LICENSE").is_file()


def test_backend_image_includes_vendored_engine():
    root = runner.ENGINE.parents[2]
    dockerfile = (root / "deploy/images/backend.Dockerfile").read_text()
    ignore = (root / ".dockerignore").read_text().splitlines()
    assert "COPY deploy/vendor deploy/vendor" in dockerfile
    assert "!deploy/vendor/" in ignore
    assert "!deploy/vendor/**" in ignore


def test_partial_results_survive_nonzero_source_failure(monkeypatch, tmp_path):
    report = {"items_by_source": {"github": [{"title": "Found", "url": "https://github.com/a/b/issues/1"}]}}
    box = FakeBox(output(json.dumps(report), exit_code=1))
    monkeypatch.setattr(runner, "RequestNetwork", FakeNetwork)
    monkeypatch.setattr(runner, "_box", lambda *args: box)
    result = runner.run(Docker("unit"), "candidate", "repo", data_dir=tmp_path)
    assert result.code == "ok"
    assert [item.title for item in result.items] == ["Found"]
