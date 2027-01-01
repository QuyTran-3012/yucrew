import runpy
import subprocess
import uuid
from pathlib import Path

from sqlalchemy import select

from aegisflow.db import tables as t
from aegisflow.orchestration import graph_cycle
from aegisflow.orchestration.code_graph import queue


def test_connected_repository_builds_without_changing_clone(
    engine, make_project, bind_repository, tmp_path, monkeypatch
):
    helpers = runpy.run_path(str(Path(__file__).parents[1] / "runtime" / "test_code_graph_docker.py"))
    project = make_project("one")
    repo = bind_repository(project)
    clones = tmp_path / "clones"
    clones.mkdir()
    commit = helpers["git_fixture"](clones / repo)
    for parent in (tmp_path, tmp_path.parent, tmp_path.parent.parent):
        parent.chmod(0o755)
    before = subprocess.check_output(["git", "status", "--porcelain", "--ignored"], cwd=clones / repo)
    with engine.begin() as conn:
        conn.execute(
            t.repository_binding.update()
            .where(t.repository_binding.c.id == repo)
            .values(remote_sha=commit, clone_path=f"clones/{repo}")
        )
        queue(conn, project, repo, commit, "connected")
    image = helpers["image_id"]()
    install = "k30-cycle-" + uuid.uuid4().hex
    assert graph_cycle.GraphCycle(engine, tmp_path, install, image=image).run(lambda: False)
    with engine.connect() as conn:
        row = conn.execute(select(t.code_graph)).one()
        assert (row.state, row.commit_sha, row.error_code) == ("ready", commit, None)
        assert row.code_files > 0
    assert subprocess.check_output(["git", "status", "--porcelain", "--ignored"], cwd=clones / repo) == before
    boxes = subprocess.check_output(
        ["docker", "ps", "-a", "--filter", f"label=aegisflow.install={install}", "--format", "{{.ID}}"]
    )
    assert not boxes


def test_stop_removes_running_graph_box(tmp_path, monkeypatch):
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    import pytest

    from aegisflow.runtime import code_graph

    for parent in (tmp_path, tmp_path.parent, tmp_path.parent.parent):
        parent.chmod(0o755)
    monkeypatch.setattr(code_graph, "_WRAPPER", "import time; time.sleep(120)")
    image = runpy.run_path(str(Path(__file__).parents[1] / "runtime" / "test_code_graph_docker.py"))[
        "image_id"
    ]()
    install = "k30-stop-" + uuid.uuid4().hex
    stopping = threading.Event()
    with ThreadPoolExecutor() as pool:
        future = pool.submit(
            code_graph._run_box, install, image, tmp_path, "update", None, stop=stopping.is_set
        )
        deadline = time.monotonic() + 15
        boxes = b""
        while time.monotonic() < deadline:
            boxes = subprocess.check_output(
                ["docker", "ps", "--filter", f"label=aegisflow.install={install}", "--format", "{{.ID}}"]
            )
            if boxes:
                break
            time.sleep(0.1)
        try:
            assert boxes
        finally:
            stopping.set()
        with pytest.raises(code_graph.GraphError, match="build_stopped"):
            future.result(timeout=15)
    boxes = subprocess.check_output(
        ["docker", "ps", "-a", "--filter", f"label=aegisflow.install={install}", "--format", "{{.ID}}"]
    )
    assert not boxes


def test_reconcile_removes_only_own_abandoned_build_box():
    image = runpy.run_path(str(Path(__file__).parents[1] / "runtime" / "test_code_graph_docker.py"))[
        "image_id"
    ]()
    install = "k30-reconcile-" + uuid.uuid4().hex
    box = subprocess.check_output(
        [
            "docker",
            "create",
            "--pull",
            "never",
            "--label",
            f"aegisflow.install={install}",
            "--label",
            "aegisflow.graph=build",
            image,
        ],
        text=True,
    ).strip()
    try:
        graph_cycle.reconcile_boxes(install)
        remaining = subprocess.check_output(
            ["docker", "ps", "-a", "--filter", f"label=aegisflow.install={install}", "--format", "{{.ID}}"]
        )
        assert not remaining
    finally:
        subprocess.run(
            ["docker", "rm", "-f", box], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False
        )


def test_same_tree_of_live_task_publishes_second_commit_without_second_box(
    engine, make_project, make_request, bind_repository, tmp_path, monkeypatch
):
    from datetime import UTC, datetime

    from aegisflow.delivery.git import commit_tree, run_git
    from aegisflow.runtime import code_graph
    from tests.runtime.test_code_graph_docker import git_fixture, image_id

    for parent in (tmp_path, tmp_path.parent, tmp_path.parent.parent):
        parent.chmod(0o755)
    clone = tmp_path / "clone"
    commit = git_fixture(clone)
    tree = run_git(clone, "rev-parse", commit + "^{tree}").decode().strip()
    twin = commit_tree(clone, tree, commit, message="same tree", at=datetime.now(UTC))
    project = make_project("tree-box")
    repository = bind_repository(project, remote_sha=commit, clone_path=str(clone))
    boxes = []
    original = code_graph._run_box

    def counted(*args, **kwargs):
        boxes.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(code_graph, "_run_box", counted)
    cycle = graph_cycle.GraphCycle(engine, tmp_path, "tree-box-" + uuid.uuid4().hex, image=image_id())
    with engine.begin() as conn:
        queue(conn, project, repository, commit, "connected")
    assert cycle.run(lambda: False)
    request = make_request(project, base_sha=commit)
    with engine.begin() as conn:
        queue(conn, project, repository, twin, "task", request_id=request)
    assert cycle.run(lambda: False)
    with engine.connect() as conn:
        rows = conn.execute(select(t.code_graph)).all()
        assert len(rows) == 2 and all(row.state == "ready" and row.tree_sha == tree for row in rows)
    assert len(boxes) == 1
    identity = graph_cycle.graph_identity(project, repository)
    first = code_graph.GraphStore(tmp_path).read(identity, commit)
    second = code_graph.GraphStore(tmp_path).read(identity, twin)
    assert first is not None and second is not None
    assert first[1] == second[1] and second[0].commit == twin
