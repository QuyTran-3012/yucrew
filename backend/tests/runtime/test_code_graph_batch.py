from pathlib import Path

import pytest

from aegisflow.runtime import code_graph


def test_batch_refuses_more_than_64(tmp_path: Path) -> None:
    question: tuple[code_graph.QueryKind, str | None] = ("def", "x")
    questions = (question,) * 65
    with pytest.raises(ValueError):
        code_graph.query_many(tmp_path, tmp_path, "repo", "a" * 40, questions, install="test", deadline_s=30)


def test_batch_missing_map_preserves_order(tmp_path: Path) -> None:
    results = code_graph.query_many(
        tmp_path, tmp_path, "repo", "a" * 40, (("def", "a"), ("tests", "b")), install="test", deadline_s=30
    )
    assert tuple(result.state for result in results) == ("no_match", "no_match")


def test_batch_does_not_wait_for_exclusive_graph_lock(tmp_path: Path) -> None:
    with code_graph.graph_access(tmp_path, exclusive=True):
        result = code_graph.query_many(
            tmp_path, tmp_path, "repo", "a" * 40, (("def", "work"),), install="test"
        )
    assert result[0].state == "failed" and result[0].code == "query_unavailable"


def test_image_check_uses_remaining_deadline(monkeypatch):
    image = "sha256:" + "a" * 64
    timeouts = []

    def inspect(*args, **kwargs):
        timeouts.append(kwargs["timeout"])
        return __import__("subprocess").CompletedProcess(args, 0, stdout=image.encode())

    monkeypatch.setattr(code_graph.subprocess, "run", inspect)
    monkeypatch.setattr(code_graph.time, "monotonic", lambda: 10.0)
    code_graph._check_image(image, 10.25)
    assert timeouts == [0.25]


def test_image_check_stops_when_stage_is_cancelled(monkeypatch):
    processes = []

    class Process:
        def __enter__(self):
            processes.append(self)
            return self

        def __exit__(self, *args):
            pass

        def kill(self):
            self.killed = True

        def communicate(self):
            return b"", b""

    monkeypatch.setattr(code_graph.subprocess, "Popen", lambda *args, **kwargs: Process())
    with pytest.raises(code_graph.GraphError, match="image_unavailable"):
        code_graph._check_image("sha256:" + "a" * 64, stop=lambda: True)
    assert processes[0].killed


@pytest.fixture
def batch(tmp_path, monkeypatch):
    import base64
    import json

    image = "sha256:" + "b" * 64
    code_graph.GraphStore(tmp_path).publish(
        "repo",
        "a" * 40,
        b'{"nodes":[],"links":[]}',
        image=image,
        files=1,
        duration=1,
        omitted=code_graph.OmittedFiles(),
    )
    calls = []
    monkeypatch.setattr(code_graph, "_check_image", lambda *_: None)
    monkeypatch.setattr(code_graph, "export_snapshot", lambda *a: calls.append("export"))

    def run(*args, **kwargs):
        calls.append("box")
        questions = kwargs["questions"]
        rows = []
        for i, (_kind, name) in enumerate(questions):
            if name == "late":
                break
            raw = b"x" * (code_graph.QUERY_BYTES + 1) if name == "huge" else f"{name}.py:1\n".encode()
            rows.append(json.dumps([i, 0, base64.b64encode(raw).decode(), name == "huge", None]))
        return 0, ("\n".join(rows) + "\n").encode(), False

    monkeypatch.setattr(code_graph, "_run_box", run)
    return calls


def test_batch_order_and_one_export_and_box(tmp_path, batch):
    results = code_graph.query_many(
        tmp_path, tmp_path, "repo", "a" * 40, (("def", "first"), ("tests", "second")), install="test"
    )
    assert [r.items[0].path for r in results] == ["first.py", "second.py"]
    assert batch == ["export", "box"]


@pytest.mark.parametrize("bad", ["-name", "has space", "has'quote", "$(touch marker)", "new\nline"])
def test_bad_name_does_not_drop_neighbors(tmp_path, batch, bad):
    results = code_graph.query_many(
        tmp_path,
        tmp_path,
        "repo",
        "a" * 40,
        (("def", "first"), ("def", bad), ("def", "second")),
        install="test",
    )
    assert [r.state for r in results] == ["found", "failed", "found"]
    assert results[1].code == "invalid_name"


def test_batch_limit_and_unreached_are_independent(tmp_path, batch):
    results = code_graph.query_many(
        tmp_path,
        tmp_path,
        "repo",
        "a" * 40,
        (("def", "first"), ("def", "huge"), ("def", "last"), ("def", "late")),
        install="test",
    )
    assert [r.state for r in results] == ["found", "failed", "found", "failed"]
    assert results[1].truncated
    assert results[3].code == "query_timeout"


def test_batch_stop_before_box(tmp_path, batch):
    results = code_graph.query_many(
        tmp_path,
        tmp_path,
        "repo",
        "a" * 40,
        (("def", "first"), ("def", "second")),
        install="test",
        stop=lambda: True,
    )
    assert all(r.state == "failed" for r in results)
    assert "box" not in batch


def test_batch_corruption_keeps_code(tmp_path):
    store = code_graph.GraphStore(tmp_path)
    path = store.path("repo", "a" * 40)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"bad")
    results = code_graph.query_many(
        tmp_path, tmp_path, "repo", "a" * 40, (("def", "x"), ("def", "y")), install="test"
    )
    assert [r.code for r in results] == ["graph_corrupt", "graph_corrupt"]


def test_batch_driver_limits_each_process_and_keeps_later_results(tmp_path):
    import base64
    import json
    import subprocess
    import sys

    tool = (
        "import sys,time; name=sys.argv[2]; time.sleep(.25 if name=='slow' else 0); "
        "print('x'*70000 if name=='huge' else 'a.py:1'); sys.exit(1 if name=='bad' else 0)"
    )
    driver = code_graph._BATCH_WRAPPER.replace("/output", str(tmp_path)).replace(
        "['graphify', kind]", f"[sys.executable, '-c', {tool!r}, kind]"
    )
    questions = [("def", name) for name in ("first", "bad", "huge", "slow", "last")]
    payload = (
        json.dumps({"questions": questions, "deadline": 5, "timeout": 0.1, "limit": 65536}).encode() + b"\n{}"
    )
    run = subprocess.run([sys.executable, "-c", driver], input=payload, capture_output=True, timeout=10)
    assert run.returncode == 0
    rows = [json.loads(line) for line in run.stdout.splitlines()]
    assert [row[0] for row in rows] == list(range(5))
    assert rows[1][1] == 1
    assert rows[2][3] and len(base64.b64decode(rows[2][2])) == 65537
    assert rows[3][4] == "query_timeout"
    assert rows[4][1] == 0


def test_batch_driver_overall_deadline_preserves_completed(tmp_path):
    import json
    import subprocess
    import sys

    tool = "import sys,time; time.sleep(.4 if sys.argv[2]=='slow' else 0); print('a.py:1')"
    driver = code_graph._BATCH_WRAPPER.replace("/output", str(tmp_path)).replace(
        "['graphify', kind]", f"[sys.executable, '-c', {tool!r}, kind]"
    )
    payload = (
        json.dumps(
            {
                "questions": [("def", n) for n in ("first", "slow", "last")],
                "deadline": 0.2,
                "timeout": 2,
                "limit": 65536,
            }
        ).encode()
        + b"\n{}"
    )
    run = subprocess.run([sys.executable, "-c", driver], input=payload, capture_output=True, timeout=10)
    rows = [json.loads(line) for line in run.stdout.splitlines()]
    assert [(r[0], r[4]) for r in rows] == [(0, None), (1, "query_timeout")]


def test_batch_stop_removes_owned_box(tmp_path, monkeypatch):
    import subprocess
    import time

    calls = []
    stopped = False

    def run(args, **kwargs):
        nonlocal stopped
        calls.append(args)
        if args[1] == "start":
            stopped = True
            time.sleep(0.2)
        return subprocess.CompletedProcess(args, 0, stdout=b"")

    monkeypatch.setattr(code_graph.subprocess, "run", run)
    with pytest.raises(code_graph.GraphError, match="build_stopped"):
        code_graph._run_box(
            "batch-stop",
            "sha256:" + "b" * 64,
            tmp_path,
            "cycles",
            None,
            graph=b"{}",
            questions=(("def", "x"),),
            stop=lambda: stopped,
        )
    name = calls[0][calls[0].index("--name") + 1]
    assert ["docker", "rm", "-f", name] in calls
    assert "aegisflow.install=batch-stop" in calls[0]


def test_batch_host_timeout_keeps_completed_answer_and_removes_box(tmp_path, monkeypatch):
    import base64
    import json
    import subprocess
    import time

    calls = []
    completed = json.dumps([0, 0, base64.b64encode(b"a.py:1\n").decode(), False, None]).encode() + b"\n"

    def run(args, **kwargs):
        calls.append(args)
        if args[1] == "start":
            raise subprocess.TimeoutExpired("docker", 1, output=completed)
        return subprocess.CompletedProcess(args, 0, stdout=b"")

    monkeypatch.setattr(code_graph.subprocess, "run", run)
    status, raw, clipped = code_graph._run_box(
        "batch-deadline",
        "sha256:" + "b" * 64,
        tmp_path,
        "cycles",
        None,
        graph=b"{}",
        questions=(("def", "a"), ("def", "b")),
        deadline=time.monotonic() + 1,
    )
    assert status == -1 and raw == completed and not clipped
    assert calls[-1][:3] == ["docker", "rm", "-f"]


def test_batch_driver_transports_names_as_data(tmp_path):
    import base64
    import json
    import subprocess
    import sys

    names = ["-name", "a'quote", "has space", "$(touch marker)", "new\nline"]
    tool = "import sys; sys.stdout.write(sys.argv[2])"
    driver = code_graph._BATCH_WRAPPER.replace("/output", str(tmp_path)).replace(
        "['graphify', kind]", f"[sys.executable, '-c', {tool!r}, kind]"
    )
    payload = (
        json.dumps(
            {"questions": [("def", name) for name in names], "deadline": 5, "timeout": 1, "limit": 65536}
        ).encode()
        + b"\n{}"
    )
    run = subprocess.run([sys.executable, "-c", driver], input=payload, capture_output=True, timeout=10)
    assert run.returncode == 0
    rows = [json.loads(line) for line in run.stdout.splitlines()]
    assert [base64.b64decode(r[2]).decode() for r in rows] == names
    assert not (tmp_path / "marker").exists()


def test_batch_stop_keeps_completed_results(tmp_path, batch, monkeypatch):
    import base64
    import json

    completed = json.dumps([0, 0, base64.b64encode(b"a.py:1\n").decode(), False, None]).encode() + b"\n"

    def stopped(*args, **kwargs):
        raise code_graph.GraphError("build_stopped", output=completed)

    monkeypatch.setattr(code_graph, "_run_box", stopped)
    results = code_graph.query_many(
        tmp_path, tmp_path, "repo", "a" * 40, (("def", "a"), ("def", "b")), install="test"
    )
    assert results[0].state == "found"
    assert results[1].state == "failed" and results[1].code == "query_failed"


def test_fork_driver_crash_timeout_and_output_limits_leave_next_child_untouched(tmp_path):
    import base64
    import json
    import subprocess
    import sys

    prefix = """import os, resource, signal, sys, time
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
state = []
def fake_main():
    state.append('child')
    name = sys.argv[2]
    if name == 'crash':
        os.kill(os.getpid(), signal.SIGKILL)
    if name == 'slow':
        time.sleep(1)
    if name == 'ambiguous':
        raise SystemExit(3)
    print('x' * 70000 if name == 'huge' else str(len(state)))
"""
    driver = prefix + code_graph._BATCH_WRAPPER.replace("/output", str(tmp_path)).replace(
        "main = prepare_queries(root / 'graph.json', settings['questions'])", "main = fake_main"
    )
    names = ("first", "crash", "ambiguous", "huge", "slow", "last")
    payload = (
        json.dumps(
            {"questions": [("def", n) for n in names], "deadline": 5, "timeout": 0.1, "limit": 4096}
        ).encode()
        + b"\n{}"
    )
    run = subprocess.run([sys.executable, "-c", driver], input=payload, capture_output=True, timeout=10)
    assert run.returncode == 0
    rows = [json.loads(line) for line in run.stdout.splitlines()]
    assert [row[0] for row in rows] == list(range(len(names)))
    assert rows[1][1] == -9 and rows[1][4] is None and rows[2][1] == 3
    assert rows[3][3] and len(base64.b64decode(rows[3][2])) == 4097
    assert rows[4][1] == -9 and rows[4][4] == "query_timeout"
    assert [base64.b64decode(rows[i][2]) for i in (0, 5)] == [b"1\n", b"1\n"]


def test_a_box_is_removed_with_enough_time_after_the_question_deadline(tmp_path, monkeypatch):
    import subprocess

    from aegisflow.runtime import code_graph

    removals = []

    def run(command, **options):
        if command[1] == "rm":
            removals.append((command[-1], options["timeout"]))
        elif command[1] == "start":
            raise subprocess.TimeoutExpired(command, options["timeout"], output=b"")
        return subprocess.CompletedProcess(command, 0, b"")

    monkeypatch.setattr(code_graph.subprocess, "run", run)
    code_graph._run_box(
        "install",
        "sha256:" + "a" * 64,
        tmp_path,
        "def",
        "x",
        graph=b"{}",
        questions=(("def", "x"),),
        deadline=code_graph.time.monotonic() - 1,
    )
    assert len(removals) == 1
    assert removals[0][0].startswith("aegisflow-graph-") and removals[0][1] >= 5
