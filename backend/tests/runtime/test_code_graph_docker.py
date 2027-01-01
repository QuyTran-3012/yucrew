from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import uuid
import zlib
from pathlib import Path

import pytest

from aegisflow.runtime import code_graph

FIXTURE = Path(__file__).parent / "fixtures/graph-sample"


def git_fixture(repo: Path, *, links: bool = False, omit_core: bool = False, framework: bool = False) -> str:
    shutil.copytree(FIXTURE, repo)
    if omit_core:
        (repo / "core.py").unlink()
    secret = repo / "credentials-test"
    secret.write_text("hidden_marker_" + uuid.uuid4().hex)
    if links:
        (repo / "inside.py").symlink_to("core.py")
        (repo / "outside.py").symlink_to("/outside")
        (repo / "parent.py").symlink_to("../outside")
    if framework:
        for name in ("web/src/app/requests/[id]/page.tsx", "web/src/app/(main)/page.tsx", "src/$lib/a.ts"):
            path = repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("export function graphExample() { return 1; }\n")
    git = repo / ".git"
    (git / "objects").mkdir(parents=True)
    (git / "refs/heads").mkdir(parents=True)
    (git / "HEAD").write_text("ref: refs/heads/main\n")
    (git / "config").write_text("[core]\nrepositoryformatversion = 0\nbare = false\n")

    def obj(kind: str, data: bytes) -> bytes:
        raw = f"{kind} {len(data)}\0".encode() + data
        digest = hashlib.sha1(raw).hexdigest()
        folder = git / "objects" / digest[:2]
        folder.mkdir(exist_ok=True)
        (folder / digest[2:]).write_bytes(zlib.compress(raw))
        return bytes.fromhex(digest)

    def tree(directory: Path) -> bytes:
        entries = []
        for path in sorted(
            directory.iterdir(), key=lambda p: p.name + ("/" if p.is_dir() and not p.is_symlink() else "")
        ):
            if path.name == ".git":
                continue
            if path.is_symlink():
                mode, content = b"120000", os.readlink(path).encode()
                oid = obj("blob", content)
            elif path.is_dir():
                mode, oid = b"40000", tree(path)
            else:
                mode, oid = b"100644", obj("blob", path.read_bytes())
            entries.append(mode + b" " + path.name.encode() + b"\0" + oid)
        return obj("tree", b"".join(entries))

    root = tree(repo).hex()
    commit = obj(
        "commit",
        (
            f"tree {root}\nauthor Test <test@invalid> 1 +0000\n"
            "committer Test <test@invalid> 1 +0000\n\nfixture\n"
        ).encode(),
    ).hex()
    (git / "refs/heads/main").write_text(commit + "\n")
    return commit


def image_id() -> str:
    return subprocess.check_output(
        [
            "docker",
            "image",
            "inspect",
            "--format",
            "{{.Id}}",
            os.environ.get("YUCREW_GRAPH_TEST_IMAGE", "aegisflow-graph:ci-images"),
        ],
        text=True,
    ).strip()


@pytest.fixture(scope="module")
def real_box(tmp_path_factory):
    root = tmp_path_factory.mktemp("graph-box")
    for parent in (root, root.parent, root.parent.parent):
        parent.chmod(0o755)
    repo = root / "repo"
    commit = git_fixture(repo, framework=True, links=True)
    data = root / "data"
    data.mkdir()
    install = "k30-product-" + uuid.uuid4().hex
    image = image_id()
    before = subprocess.check_output(["git", "status", "--porcelain", "--ignored"], cwd=repo)
    metadata = code_graph.build(repo, data, "sample", commit, install=install, image=image)
    try:
        yield root, repo, data, commit, install, image, metadata, before
    finally:
        rows = subprocess.check_output(
            ["docker", "ps", "-a", "--filter", f"label=aegisflow.install={install}", "--format", "{{.ID}}"],
            text=True,
        )
        assert not rows.strip()
        volumes = subprocess.check_output(
            [
                "docker",
                "volume",
                "ls",
                "--filter",
                f"label=aegisflow.install={install}",
                "--format",
                "{{.Name}}",
            ],
            text=True,
        )
        assert not volumes.strip()


def test_box_build_excludes_secrets_and_links(real_box):
    root, repo, data, commit, install, image, metadata, before = real_box
    assert metadata.code_files > 0
    assert metadata.omitted is not None and metadata.omitted.link == 3
    snapshot = root / "check-snapshot"
    stats = code_graph.export_snapshot(repo, commit, snapshot)
    assert stats.omitted.link == 3
    assert all(
        not (snapshot / name).exists() and not (snapshot / name).is_symlink()
        for name in ("inside.py", "outside.py", "parent.py")
    )
    graph = code_graph.GraphStore(data).read("sample", commit)
    assert graph is not None and b"hidden_marker_" not in graph[1]
    assert all(name.encode() not in graph[1] for name in ("inside.py", "outside.py", "parent.py"))
    assert before == subprocess.check_output(["git", "status", "--porcelain", "--ignored"], cwd=repo)


@pytest.mark.parametrize(
    ("kind", "name"),
    (
        ("callers", "changed"),
        ("tests", "changed"),
        ("def", "changed"),
        ("outline", "core.py"),
        ("importers", "core.py"),
        ("god-nodes", None),
        ("cycles", None),
    ),
)
def test_box_query_finds_requested_kind(real_box, kind, name):
    _, repo, data, commit, install, _, _, _ = real_box
    result = code_graph.query(repo, data, "sample", commit, kind, name, install=install)
    assert result.state == "found", (kind, result.state)
    assert "hidden_marker_" not in result.model_dump_json()


@pytest.mark.parametrize(
    "path", ("web/src/app/requests/[id]/page.tsx", "web/src/app/(main)/page.tsx", "src/$lib/a.ts")
)
def test_box_finds_framework_paths(real_box, path):
    _, repo, data, commit, install, _, _, _ = real_box
    result = code_graph.query(repo, data, "sample", commit, "outline", path, install=install)
    assert result.state == "found"
    assert any(item.path == path for item in result.items)


def test_box_ambiguous_def_keeps_choices(real_box):
    _, repo, data, commit, install, _, _, _ = real_box
    result = code_graph.query(repo, data, "sample", commit, "def", "duplicate", install=install)
    assert result.state == "ambiguous"
    assert len(result.items) >= 2 and all(item.path and item.line for item in result.items)


@pytest.mark.parametrize(
    ("kind", "name", "state"),
    (
        ("callers", "left_value", "none_found"),
        ("callers", "removed", "no_match"),
        ("outline", "same.py", "ambiguous"),
        ("importers", "same.py", "ambiguous"),
    ),
)
def test_box_distinguishes_empty_missing_and_ambiguous(real_box, kind, name, state):
    _, repo, data, commit, install, _, _, _ = real_box
    assert code_graph.query(repo, data, "sample", commit, kind, name, install=install).state == state


def test_box_callers_shows_direct_not_dynamic(real_box):
    _, repo, data, commit, install, _, _, _ = real_box
    result = code_graph.query(repo, data, "sample", commit, "callers", "changed", install=install)
    paths = {item.path for item in result.items}
    assert {"first.py", "second.py"} <= paths
    assert "dynamic.py" not in paths


def test_small_repository_function_has_three_calling_files(real_box):
    _, repo, data, commit, install, _, _, _ = real_box
    result = code_graph.query(repo, data, "sample", commit, "callers", "changed", install=install)
    assert {"first.py", "second.py", "tests/check_core.py"} <= {item.path for item in result.items}


def test_box_builds_incremental_commit_and_removes_deleted_nodes(real_box):
    root, repo, data, commit, install, image, _, before = real_box
    tree_line = subprocess.check_output(["git", "cat-file", "-p", commit], cwd=repo).splitlines()[0]
    body = (
        tree_line
        + b"\nparent "
        + commit.encode()
        + b"\nauthor T <t@invalid> 2 +0000\ncommitter T <t@invalid> 2 +0000\n\nsecond\n"
    )
    raw = f"commit {len(body)}\0".encode() + body
    second = hashlib.sha1(raw).hexdigest()
    folder = repo / ".git/objects" / second[:2]
    folder.mkdir(exist_ok=True)
    (folder / second[2:]).write_bytes(zlib.compress(raw))
    assert code_graph.build(repo, data, "sample", second, install=install, image=image).commit == second
    without_core = root / "without-core"
    deleted = git_fixture(without_core, omit_core=True)
    shutil.copytree(without_core / ".git/objects", repo / ".git/objects", dirs_exist_ok=True)
    code_graph.build(repo, data, "sample", deleted, install=install, image=image)
    deleted_graph = code_graph.GraphStore(data).read("sample", deleted)
    assert deleted_graph is not None
    assert all(
        str(node.get("source_file") or "").split("/")[-1] != "core.py"
        for node in json.loads(deleted_graph[1])["nodes"]
    )
    assert (
        code_graph.query(repo, data, "sample", deleted, "callers", "changed", install=install).state
        == "no_match"
    )
    assert before == subprocess.check_output(["git", "status", "--porcelain", "--ignored"], cwd=repo)


def test_box_output_limit_rejects_partial_graph(real_box, monkeypatch):
    _, repo, data, commit, install, image, _, _ = real_box
    monkeypatch.setattr(code_graph, "OUTPUT_BYTES", 16 * 1024)
    with pytest.raises(code_graph.GraphError, match="build_failed"):
        code_graph.build(repo, data, "full", commit, install=install, image=image)
    assert code_graph.GraphStore(data).read("full", commit) is None


def test_box_build_timeout_is_enforced(real_box, monkeypatch):
    _, repo, data, commit, install, image, _, _ = real_box
    monkeypatch.setattr(code_graph, "TIMEOUT_SECONDS", 0.01)
    with pytest.raises(code_graph.GraphError, match="graph_timeout"):
        code_graph.build(repo, data, "timeout", commit, install=install, image=image)


def test_pinned_code_extensions_match_image() -> None:
    install = "k30-extensions-" + uuid.uuid4().hex
    result = subprocess.check_output(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--cpus",
            "2",
            "--label",
            f"aegisflow.install={install}",
            "--entrypoint",
            "python",
            image_id(),
            "-c",
            "import json; from graphify.detect import CODE_EXTENSIONS; "
            "print(json.dumps(sorted(CODE_EXTENSIONS)))",
        ],
        text=True,
    )
    expected = {ext.lower() for ext in json.loads(result)} - {".json", ".yaml", ".yml"}
    assert code_graph._CODE_EXTENSIONS == expected


def test_box_many_keeps_order_and_failures_separate(real_box):
    _, repo, data, commit, install, _, _, _ = real_box
    results = code_graph.query_many(
        repo,
        data,
        "sample",
        commit,
        (("def", "changed"), ("def", "-invalid"), ("def", "never_exists"), ("cycles", None)),
        install=install,
    )
    assert [r.state for r in results] == ["found", "failed", "no_match", "found"]
    assert results[1].code == "invalid_name"


def test_box_batch_stop_keeps_completed_answer_and_removes_box(real_box, monkeypatch):
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    _, repo, data, commit, install, _, _, _ = real_box
    driver = code_graph._BATCH_WRAPPER.replace(
        "    remaining = end - time.monotonic()",
        "    if index == 1: time.sleep(120)\n    remaining = end - time.monotonic()",
    )
    monkeypatch.setattr(code_graph, "_BATCH_WRAPPER", driver)
    stopped = threading.Event()
    with ThreadPoolExecutor() as pool:
        future = pool.submit(
            code_graph.query_many,
            repo,
            data,
            "sample",
            commit,
            (("def", "changed"), ("def", "changed")),
            install=install,
            stop=stopped.is_set,
        )
        end = time.monotonic() + 15
        answered = False
        try:
            while time.monotonic() < end:
                boxes = (
                    subprocess.check_output(
                        [
                            "docker",
                            "ps",
                            "--filter",
                            f"label=aegisflow.install={install}",
                            "--format",
                            "{{.ID}}",
                        ]
                    )
                    .decode()
                    .splitlines()
                )
                if boxes:
                    logs = subprocess.run(["docker", "logs", boxes[0]], capture_output=True, check=False)
                    if logs.stdout.strip():
                        answered = True
                        break
                time.sleep(0.1)
            assert answered
        finally:
            stopped.set()
        results = future.result(timeout=15)
    assert results[0].state == "found"
    assert results[1].state == "failed" and results[1].code == "query_failed"
    assert not subprocess.check_output(
        ["docker", "ps", "-a", "--filter", f"label=aegisflow.install={install}", "--format", "{{.ID}}"]
    )


def test_box_batch_loads_graph_once_and_matches_plain_cli(real_box, monkeypatch):
    from typing import cast

    _, repo, data, commit, install, image, _, _ = real_box
    source = data / "batch-source"
    code_graph.export_snapshot(repo, commit, source)
    stored = code_graph.GraphStore(data).read("sample", commit)
    assert stored is not None
    questions: tuple[tuple[code_graph.QueryKind, str | None], ...] = (
        ("def", "changed"),
        ("def", "duplicate"),
        ("def", "no_such_symbol"),
        ("callers", "changed"),
        ("tests", "changed"),
        ("outline", "core.py"),
        ("outline", "no-file.py"),
        ("importers", "core.py"),
        ("importers", "no-file.py"),
        ("god-nodes", None),
        ("cycles", None),
        (cast(code_graph.QueryKind, "affected"), "changed"),
        (cast(code_graph.QueryKind, "affected"), "no_such_symbol"),
        (cast(code_graph.QueryKind, "affected"), "duplicate"),
    )
    original = code_graph._BATCH_WRAPPER
    prefix = """import os, pathlib
reads = [0]
parent = os.getpid()
read_text = pathlib.Path.read_text
def counted(path, *args, **kwargs):
    if str(path) == '/output/graphify-out/graph.json':
        assert os.getpid() == parent, 'child reloaded the graph'
        reads[0] += 1
    return read_text(path, *args, **kwargs)
pathlib.Path.read_text = counted
"""
    suffix = "\nprint(json.dumps({'graph_reads': reads[0]}), flush=True)\n"
    monkeypatch.setattr(code_graph, "_BATCH_WRAPPER", prefix + original + suffix)
    status, raw, clipped = code_graph._run_box(
        install, image, source, "cycles", None, graph=stored[1], questions=questions
    )
    assert status == 0 and not clipped
    lines = [json.loads(line) for line in raw.splitlines()]
    assert lines[-1] == {"graph_reads": 1}
    fast = lines[:-1]
    assert len(fast) == len(questions)
    assert {row[1] for row in fast} >= {0, 3, 4}
    for patch in (
        "import importlib.metadata\nimportlib.metadata.version = lambda _: 'other-version'\n",
        "import graphify.terse\ngraphify.terse.load_graph = lambda path: None\n",
    ):
        monkeypatch.setattr(code_graph, "_BATCH_WRAPPER", patch + prefix + original + suffix)
        status, raw, clipped = code_graph._run_box(
            install, image, source, "cycles", None, graph=stored[1], questions=questions
        )
        assert status == 0 and not clipped
        plain = [json.loads(line) for line in raw.splitlines()]
        assert plain[-1] == {"graph_reads": 0}
        assert plain[:-1] == fast


def test_box_repository_batch_speed_and_shared_memory(tmp_path, monkeypatch):
    import time

    repo = Path(__file__).resolve().parents[3]
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    for parent in (tmp_path, tmp_path.parent, tmp_path.parent.parent):
        parent.chmod(0o755)
    image = image_id()
    install = "g2-many-speed-" + uuid.uuid4().hex
    metadata = code_graph.build(repo, tmp_path, "repository-benchmark", commit, install=install, image=image)
    stats = []
    original = code_graph._run_box
    metrics = """
import json
sys.stdout.flush()
sys.stdout.buffer.flush()
print(json.dumps({'box_peak': int(pathlib.Path('/sys/fs/cgroup/memory.peak').read_text()),
                  'box_limit': int(pathlib.Path('/sys/fs/cgroup/memory.max').read_text())}), flush=True)
"""
    monkeypatch.setattr(code_graph, "_WRAPPER", code_graph._WRAPPER + metrics)
    monkeypatch.setattr(code_graph, "_BATCH_WRAPPER", code_graph._BATCH_WRAPPER + metrics)

    def measured(*args, **kwargs):
        code, raw, clipped = original(*args, **kwargs)
        records = raw.splitlines(keepends=True)
        stats.append(json.loads(records[-1]))
        return code, b"".join(records[:-1]), clipped

    monkeypatch.setattr(code_graph, "_run_box", measured)
    timings = []
    question: tuple[code_graph.QueryKind, str | None] = ("def", "queue_task_graph")
    for count in (1, 10, 40, 64):
        start = time.monotonic()
        results = code_graph.query_many(
            repo,
            tmp_path,
            "repository-benchmark",
            commit,
            (question,) * count,
            install=install,
            deadline_s=120,
        )
        elapsed = time.monotonic() - start
        assert len(results) == count and all(r.state == "found" for r in results)
        assert stats[-1]["box_limit"] == code_graph.MEMORY_BYTES
        assert 0 < stats[-1]["box_peak"] < stats[-1]["box_limit"]
        timings.append({"questions": count, "seconds": elapsed, **stats[-1]})
    start = time.monotonic()
    default_results = code_graph.query_many(
        repo,
        tmp_path,
        "repository-benchmark",
        commit,
        (question,) * 40,
        install=install,
    )
    default_seconds = time.monotonic() - start
    assert len(default_results) == 40 and all(r.state == "found" for r in default_results)
    assert default_seconds <= 60
    evidence = {
        "default_40_seconds": default_seconds,
        "default_40_memory": stats[-1],
        "commit": commit,
        "image": image,
        "tool": code_graph.TOOL_VERSION,
        "code_files": metadata.code_files,
        "graph_bytes": metadata.size_bytes,
        "measurements": timings,
    }
    (tmp_path / "measurements.json").write_text(json.dumps(evidence, indent=2) + "\n")
    print(json.dumps(evidence), flush=True)
    assert timings[2]["seconds"] <= 60
    assert timings[2]["seconds"] < timings[0]["seconds"] * 40
