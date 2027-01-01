from pathlib import Path

import pytest

from aegisflow.runtime.code_graph import GraphError, container_args, parse_query


def test_query_content_not_just_exit_code() -> None:
    assert parse_query("callers", 0, b"rg agrees\n").state == "none_found"
    assert parse_query("def", 0, b"a.py:1  def same():\nb.py:2  def same():\n").state == "ambiguous"
    assert parse_query("callers", 4, b"").state == "no_match"
    assert parse_query("callers", 3, b"").state == "ambiguous"
    assert parse_query("callers", 0, b"garbage\n").state == "failed"
    result = parse_query("callers", 0, b"a.py:4  caller()\nrg agrees\n")
    assert result.state == "found"
    assert result.items[0].path == "a.py" and result.items[0].line == 4
    assert result.items[0].name == "caller"


def test_query_rejects_control_characters() -> None:
    assert parse_query("callers", 0, b"a.py:4  caller\x1b()\n").state == "failed"


def test_query_options_cannot_be_injected(tmp_path: Path) -> None:
    with pytest.raises(GraphError):
        container_args("install-1", "sha256:" + "a" * 64, tmp_path, "callers", "--help")


def test_box_protections_are_explicit(tmp_path: Path) -> None:
    args = container_args("install-1", "sha256:" + "a" * 64, tmp_path, "callers", "target")
    for pair in (
        ("--network", "none"),
        ("--user", "10001:10001"),
        ("--cap-drop", "ALL"),
        ("--security-opt", "no-new-privileges"),
    ):
        assert any(args[i : i + 2] == pair for i in range(len(args) - 1))
    for option in ("--read-only", "--memory", "--cpus", "--pids-limit", "--ulimit"):
        assert option in args
    assert "target" in args and args[-1] != "target"


def test_snapshot_filters_protected_generated_and_secret_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from aegisflow.runtime import code_graph

    data = {
        "src/main.py": b"def good(): pass\n",
        ".env": b"private",
        "node_modules/a.py": b"pass",
        "src/private.py": b"token = " + b'"sk-' + b"x" * 40 + b'"',
    }

    class Tree:
        def __init__(self, repo: Path, sha: str):
            pass

        def paths(self):
            return tuple(SimpleNamespace(path=p, kind="file", size=len(v)) for p, v in data.items())

        def read_many(self, paths, limit):
            return ({p: data[p] for p in paths}, {})

    monkeypatch.setattr(code_graph, "SourceTree", Tree)
    count = code_graph.export_snapshot(tmp_path, "a" * 40, tmp_path / "snapshot").code_files
    assert count == 1
    assert (tmp_path / "snapshot/src/main.py").is_file()
    assert not (tmp_path / "snapshot/.env").exists()
    assert not (tmp_path / "snapshot/node_modules").exists()
    assert not (tmp_path / "snapshot/src/private.py").exists()


def test_snapshot_omits_symlinks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from aegisflow.runtime import code_graph

    class Tree:
        def __init__(self, repo: Path, sha: str):
            pass

        def paths(self):
            return (SimpleNamespace(path="out.py", kind="symlink", size=None),)

    monkeypatch.setattr(code_graph, "SourceTree", Tree)
    assert code_graph.export_snapshot(tmp_path, "a" * 40, tmp_path / "snapshot").code_files == 0
    assert not (tmp_path / "snapshot/out.py").exists()


def test_store_publish_is_immutable_and_checks_hash(tmp_path: Path) -> None:
    from aegisflow.runtime.code_graph import GraphStore

    store = GraphStore(tmp_path)
    graph = b'{"nodes":[],"links":[]}'
    first = store.publish("repository-a", "a" * 40, graph, image="sha256:" + "b" * 64, files=1, duration=1.0)
    second = store.publish("repository-a", "a" * 40, graph, image="sha256:" + "b" * 64, files=1, duration=2.0)
    assert first == second
    saved = store.read("repository-a", "a" * 40)
    assert saved is not None and saved[1] == graph
    assert store.read("repository-b", "a" * 40) is None
    first_path = store.path("repository-a", "a" * 40)
    first_path.write_bytes(b"bad")
    with pytest.raises(GraphError, match="graph_corrupt"):
        store.read("repository-a", "a" * 40)


def test_build_publishes_only_success_and_reuses_same_repository_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aegisflow.runtime import code_graph

    graph = b'{"nodes":[],"links":[]}'
    store = code_graph.GraphStore(tmp_path)
    store.publish("one", "a" * 40, graph, image="sha256:" + "b" * 64, files=1, duration=1.0)
    monkeypatch.setattr(
        code_graph,
        "export_snapshot",
        lambda *_: code_graph.SnapshotStats(code_files=1, omitted=code_graph.OmittedFiles()),
    )
    calls = []

    def run(*args, **kwargs):
        calls.append(kwargs.get("graph"))
        return (0, graph, False)

    monkeypatch.setattr(code_graph, "_run_box", run)
    monkeypatch.setattr(code_graph, "_check_image", lambda *_: None)
    metadata = code_graph.build(
        tmp_path,
        tmp_path,
        "one",
        "c" * 40,
        install="test",
        image="sha256:" + "b" * 64,
        previous_commit="a" * 40,
    )
    assert metadata.commit == "c" * 40 and calls == [graph]
    code_graph.build(
        tmp_path,
        tmp_path,
        "two",
        "c" * 40,
        install="test",
        image="sha256:" + "b" * 64,
        previous_commit="a" * 40,
    )
    assert calls[-1] is None
    monkeypatch.setattr(code_graph, "_run_box", lambda *a, **k: (1, b"partial", False))
    with pytest.raises(GraphError, match="build_failed"):
        code_graph.build(tmp_path, tmp_path, "one", "d" * 40, install="test", image="sha256:" + "b" * 64)
    assert store.read("one", "d" * 40) is None


def test_forced_build_runs_even_when_map_exists(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from aegisflow.runtime import code_graph

    graph = b'{"nodes":[],"links":[]}'
    image = "sha256:" + "b" * 64
    code_graph.GraphStore(tmp_path).publish("one", "a" * 40, graph, image=image, files=1, duration=1)
    monkeypatch.setattr(code_graph, "_check_image", lambda *_: None)
    monkeypatch.setattr(
        code_graph,
        "export_snapshot",
        lambda *_: code_graph.SnapshotStats(code_files=1, omitted=code_graph.OmittedFiles()),
    )
    calls = []
    monkeypatch.setattr(code_graph, "_run_box", lambda *a, **k: calls.append(True) or (0, graph, False))
    code_graph.build(tmp_path, tmp_path, "one", "a" * 40, install="test", image=image)
    assert not calls
    code_graph.build(tmp_path, tmp_path, "one", "a" * 40, install="test", image=image, force=True)
    assert calls == [True]


def test_query_names_commit_and_fails_when_output_is_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aegisflow.runtime import code_graph

    graph = b'{"nodes":[],"links":[]}'
    code_graph.GraphStore(tmp_path).publish(
        "one", "a" * 40, graph, image="sha256:" + "b" * 64, files=1, duration=1.0
    )
    monkeypatch.setattr(
        code_graph,
        "export_snapshot",
        lambda *_: code_graph.SnapshotStats(code_files=1, omitted=code_graph.OmittedFiles()),
    )
    monkeypatch.setattr(code_graph, "_check_image", lambda *_: None)
    monkeypatch.setattr(code_graph, "_run_box", lambda *a, **k: (0, b"garbage", False))
    result = code_graph.query(tmp_path, tmp_path, "one", "a" * 40, "callers", "removed", install="test")
    assert result.state == "failed"


def test_definition_and_importers_accept_path_and_line_only() -> None:
    for kind in ("def", "importers"):
        result = parse_query(kind, 0, b"core.py:1\n")
        assert result.state == "found"
        assert result.items[0].path == "core.py" and result.items[0].line == 1


def test_store_concurrent_publish_leaves_one_complete_entry(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    from aegisflow.runtime.code_graph import GraphStore

    store = GraphStore(tmp_path)
    graph = b'{"nodes":[],"links":[]}'

    def publish(index: int):
        return store.publish(
            "same", "a" * 40, graph, image="sha256:" + "b" * 64, files=1, duration=float(index)
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = tuple(pool.map(publish, range(8)))
    assert len({item.model_dump_json() for item in results}) == 1
    saved = store.read("same", "a" * 40)
    assert saved is not None and saved[1] == graph


def test_store_rejects_partial_and_does_not_publish(tmp_path: Path) -> None:
    from aegisflow.runtime.code_graph import GraphStore

    store = GraphStore(tmp_path)
    with pytest.raises(GraphError, match="graph_invalid"):
        store.publish("same", "a" * 40, b'{"nodes":', image="sha256:" + "b" * 64, files=1, duration=1)
    assert store.read("same", "a" * 40) is None


@pytest.mark.parametrize(
    "option",
    [
        "--read-only",
        "--user",
        "--network",
        "--cap-drop",
        "--security-opt",
        "--cpus",
        "--memory",
        "--pids-limit",
        "--ulimit",
    ],
)
def test_each_box_protection_is_required(tmp_path: Path, option: str) -> None:
    args = container_args("test", "sha256:" + "a" * 64, tmp_path, "callers", "target")

    def check(arguments: tuple[str, ...]) -> None:
        for required in (
            "--read-only",
            "--user",
            "--network",
            "--cap-drop",
            "--security-opt",
            "--cpus",
            "--memory",
            "--pids-limit",
            "--ulimit",
        ):
            assert required in arguments

    check(args)
    weakened = tuple(item for item in args if item != option)
    with pytest.raises(AssertionError):
        check(weakened)


def test_missing_image_returns_code_without_touching_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aegisflow.runtime import code_graph

    def unavailable(*args, **kwargs):
        raise FileNotFoundError

    monkeypatch.setattr(code_graph.subprocess, "run", unavailable)
    with pytest.raises(GraphError, match="image_unavailable"):
        code_graph.build(tmp_path, tmp_path, "repo", "a" * 40, install="test", image="sha256:" + "b" * 64)
    assert not (tmp_path / "code-graphs").exists()


def test_generated_files_are_excluded() -> None:
    from aegisflow.runtime.code_graph import _indexable

    for name in (
        "generated/client.ts",
        "src/api.generated.ts",
        "src/message_pb2.py",
        "vendor/third.py",
        "src/bundle.min.js",
        "node_modules/pkg/a.js",
    ):
        assert not _indexable(name)
    assert _indexable("src/main.py")


def test_query_rejects_unicode_controls() -> None:
    assert parse_query("callers", 0, "a.py:1  f\u202e()\n".encode()).state == "failed"


def test_build_automatically_uses_prior_graph_from_same_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aegisflow.runtime import code_graph

    graph = b'{"nodes":[],"links":[]}'
    store = code_graph.GraphStore(tmp_path)
    store.publish("repo", "a" * 40, graph, image="sha256:" + "b" * 64, files=1, duration=1)
    monkeypatch.setattr(
        code_graph,
        "export_snapshot",
        lambda *_: code_graph.SnapshotStats(code_files=1, omitted=code_graph.OmittedFiles()),
    )
    monkeypatch.setattr(code_graph, "_check_image", lambda *_: None)
    seen = []

    def run(*args, **kwargs):
        seen.append(kwargs.get("graph"))
        return 0, graph, False

    monkeypatch.setattr(code_graph, "_run_box", run)
    code_graph.build(tmp_path, tmp_path, "repo", "b" * 40, install="test", image="sha256:" + "b" * 64)
    assert seen == [graph]


def test_store_refuses_link_at_entry(tmp_path: Path) -> None:
    from aegisflow.runtime.code_graph import GraphStore

    store = GraphStore(tmp_path)
    path = store.path("repo", "a" * 40)
    path.parent.mkdir(parents=True)
    path.symlink_to(tmp_path / "elsewhere")
    with pytest.raises(GraphError, match="graph_corrupt"):
        store.read("repo", "a" * 40)


def test_box_creates_before_start_and_removes_owned_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    from aegisflow.runtime import code_graph

    calls = []

    def run(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, stdout=b"{}")

    monkeypatch.setattr(code_graph.subprocess, "run", run)
    code_graph._run_box("test", "sha256:" + "a" * 64, tmp_path, "update", None)
    assert calls[0][1] == "create"
    name = calls[0][calls[0].index("--name") + 1]
    assert calls[1][1:4] == ("start", "--attach", "--interactive")
    assert calls[1][-1] == name
    assert calls[2] == ["docker", "rm", "-f", name]


def test_create_timeout_attempts_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    from aegisflow.runtime import code_graph

    calls = []

    def run(args, **kwargs):
        calls.append(args)
        if len(calls) == 1:
            raise subprocess.TimeoutExpired("docker", 30)
        # Docker trả lời chậm: hộp chỉ hiện ra ở lần hỏi thứ hai, sau khi lệnh tạo đã hết giờ.
        late = b"late-box" if args[1] == "ps" and sum(call[1] == "ps" for call in calls) == 2 else b""
        return subprocess.CompletedProcess(args, 0, stdout=late)

    monkeypatch.setattr(code_graph.subprocess, "run", run)
    with pytest.raises(GraphError, match="graph_timeout"):
        code_graph._run_box("test", "sha256:" + "a" * 64, tmp_path, "update", None)
    label = next(value for value in calls[0] if value.startswith("aegisflow.call="))
    assert f"label={label}" in calls[1]
    assert ("docker", "rm", "-f", "late-box") in calls
    assert calls[-1] == ["docker", "rm", "-f", calls[0][calls[0].index("--name") + 1]]


def test_snapshot_omits_content_marked_as_generated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from aegisflow.runtime import code_graph

    class Tree:
        def __init__(self, repo: Path, sha: str):
            pass

        def paths(self):
            return (SimpleNamespace(path="src/client.py", kind="file", size=80),)

        def read_many(self, paths, limit):
            return ({"src/client.py": b"# Code generated by tooling. DO NOT EDIT.\n"}, {})

    monkeypatch.setattr(code_graph, "SourceTree", Tree)
    assert code_graph.export_snapshot(tmp_path, "a" * 40, tmp_path / "snapshot").code_files == 0


def test_untrusted_query_output_is_masked_before_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    from aegisflow.runtime import code_graph

    called = []

    def mask(raw: bytes) -> bytes:
        called.append(raw)
        return b"[line withheld]\n"

    monkeypatch.setattr(code_graph, "mask_secrets", mask)
    result = code_graph.parse_query("callers", 0, b"file.py:1  caller()\n")
    assert called and result.state == "failed"


def test_build_reports_missing_image_even_if_entry_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aegisflow.runtime import code_graph

    code_graph.GraphStore(tmp_path).publish(
        "repo", "a" * 40, b'{"nodes":[],"links":[]}', image="sha256:" + "b" * 64, files=1, duration=1
    )

    def unavailable(image: str) -> None:
        raise GraphError("image_unavailable")

    monkeypatch.setattr(code_graph, "_check_image", unavailable)
    with pytest.raises(GraphError, match="image_unavailable"):
        code_graph.build(tmp_path, tmp_path, "repo", "a" * 40, install="test", image="unavailable")


def test_unreasonably_large_line_number_is_failed() -> None:
    result = parse_query("callers", 0, b"a.py:" + b"9" * 5000 + b"  caller()\n")
    assert result.state == "failed"


def test_malformed_deep_graph_produces_code(tmp_path: Path) -> None:
    from aegisflow.runtime.code_graph import GraphStore

    raw = b'{"nodes":' + b"[" * 50000 + b"]" * 50000 + b',"links":[]}'
    with pytest.raises(GraphError, match="graph_invalid"):
        GraphStore(tmp_path).publish("repo", "a" * 40, raw, image="sha256:" + "b" * 64, files=1, duration=1)


def test_invalid_repository_identity_returns_only_code(tmp_path: Path) -> None:
    from aegisflow.runtime.code_graph import GraphStore

    with pytest.raises(GraphError, match="invalid_identity"):
        GraphStore(tmp_path).path("\ud800", "a" * 40)


def test_failed_truncated_query_reports_truncation() -> None:
    result = parse_query("callers", 0, b"unreadable", truncated=True)
    assert result.state == "failed" and result.truncated
    assert parse_query("callers", 0, b"x" * (64 * 1024 + 1)).truncated


def test_uncertain_cleanup_is_reported_as_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    from aegisflow.runtime import code_graph

    calls = 0

    def run(args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise subprocess.TimeoutExpired("docker", 30)
        return subprocess.CompletedProcess(args, 1, stdout=b"")

    monkeypatch.setattr(code_graph.subprocess, "run", run)
    with pytest.raises(GraphError, match="cleanup_failed"):
        code_graph._run_box("test", "sha256:" + "a" * 64, tmp_path, "update", None)


def test_query_exposes_cleanup_failure_as_code_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from aegisflow.runtime import code_graph

    code_graph.GraphStore(tmp_path).publish(
        "repo", "a" * 40, b'{"nodes":[],"links":[]}', image="sha256:" + "b" * 64, files=1, duration=1
    )
    monkeypatch.setattr(code_graph, "_check_image", lambda *_: None)
    monkeypatch.setattr(
        code_graph,
        "export_snapshot",
        lambda *_: code_graph.SnapshotStats(code_files=1, omitted=code_graph.OmittedFiles()),
    )

    def run(*args, **kwargs):
        raise GraphError("cleanup_failed")

    monkeypatch.setattr(code_graph, "_run_box", run)
    result = code_graph.query(tmp_path, tmp_path, "repo", "a" * 40, "callers", "name", install="test")
    assert result.state == "failed" and result.code == "cleanup_failed"


def test_unreadable_output_has_failure_code() -> None:
    result = parse_query("callers", 0, b"unreadable")
    assert result.state == "failed" and result.code == "query_output_invalid"


def test_common_vendored_directories_are_excluded() -> None:
    from aegisflow.runtime.code_graph import _indexable

    for path in ("third_party/lib/a.py", "third-party/lib/a.py", "vendored/a.py"):
        assert not _indexable(path)


def test_output_limit_is_part_of_box_arguments(tmp_path: Path) -> None:
    from aegisflow.runtime.code_graph import OUTPUT_BYTES

    args = container_args("test", "sha256:" + "a" * 64, tmp_path, "callers", "name")
    assert f"/output:rw,nosuid,nodev,noexec,size={OUTPUT_BYTES},uid=10001,gid=10001" in args
    assert not any("dst=/output" in item for item in args)


@pytest.mark.parametrize(
    "name", ["web/src/app/requests/[id]/page.tsx", "web/src/app/(main)/page.tsx", "src/$lib/a.ts"]
)
def test_graph_accepts_framework_paths(tmp_path: Path, name: str) -> None:
    for kind in ("outline", "importers"):
        assert name in container_args("test", "sha256:" + "a" * 64, tmp_path, kind, name)


def test_ambiguous_def_retains_choices() -> None:
    result = parse_query("def", 0, b"a.py:1  def same():\nb.py:2  def same():\n")
    assert result.state == "ambiguous"
    assert [(item.path, item.line) for item in result.items] == [("a.py", 1), ("b.py", 2)]


def test_framework_extensions_are_indexable() -> None:
    from aegisflow.runtime.code_graph import _indexable

    for suffix in ("vue", "svelte", "astro", "mts", "cts", "lua", "dart", "ex", "exs", "tf", "bash"):
        assert _indexable("src/main." + suffix), suffix


def test_corrupt_graph_is_rebuilt_and_not_used_as_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aegisflow.runtime import code_graph

    graph = b'{"nodes":[],"links":[]}'
    image = "sha256:" + "b" * 64
    store = code_graph.GraphStore(tmp_path)
    store.publish("repo", "a" * 40, graph, image=image, files=1, duration=1)
    store.path("repo", "a" * 40).write_bytes(b"corrupt")
    monkeypatch.setattr(
        code_graph,
        "export_snapshot",
        lambda *_: code_graph.SnapshotStats(code_files=1, omitted=code_graph.OmittedFiles()),
    )
    monkeypatch.setattr(code_graph, "_check_image", lambda *_: None)
    seen = []

    def run(*args, **kwargs):
        seen.append(kwargs.get("graph"))
        return 0, graph, False

    monkeypatch.setattr(code_graph, "_run_box", run)
    assert (
        code_graph.query(tmp_path, tmp_path, "repo", "a" * 40, "def", "x", install="test").code
        == "graph_corrupt"
    )
    code_graph.build(tmp_path, tmp_path, "repo", "c" * 40, install="test", image=image)
    code_graph.build(tmp_path, tmp_path, "repo", "a" * 40, install="test", image=image)
    assert seen[0] is None
    assert store.read("repo", "a" * 40) is not None


def test_cache_from_different_image_is_not_used(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from aegisflow.runtime import code_graph

    graph = b'{"nodes":[],"links":[]}'
    code_graph.GraphStore(tmp_path).publish(
        "repo", "a" * 40, graph, image="sha256:" + "a" * 64, files=1, duration=1
    )
    monkeypatch.setattr(
        code_graph,
        "export_snapshot",
        lambda *_: code_graph.SnapshotStats(code_files=1, omitted=code_graph.OmittedFiles()),
    )
    monkeypatch.setattr(code_graph, "_check_image", lambda *_: None)
    seen = []

    def run(*args, **kwargs):
        seen.append(kwargs.get("graph"))
        return 0, graph, False

    monkeypatch.setattr(code_graph, "_run_box", run)
    code_graph.build(tmp_path, tmp_path, "repo", "b" * 40, install="test", image="sha256:" + "b" * 64)
    assert seen == [None]


def test_query_has_shorter_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    from aegisflow.runtime import code_graph

    timeouts = []

    def run(args, **kwargs):
        if args[1] == "start":
            timeouts.append(kwargs["timeout"])
        return subprocess.CompletedProcess(args, 0, stdout=b"{}")

    monkeypatch.setattr(code_graph.subprocess, "run", run)
    code_graph._run_box("test", "sha256:" + "a" * 64, tmp_path, "def", "x")
    assert 5 < timeouts[0] <= 30


def test_snapshot_counts_exclusions_and_query_marks_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from aegisflow.runtime import code_graph

    class Tree:
        def __init__(self, repo, commit, *, deadline=None, stop=None):
            pass

        def paths(self):
            return tuple(
                SimpleNamespace(path=p, kind=k, size=s)
                for p, k, s in (
                    ("main.py", "file", 4),
                    (".env", "file", 1),
                    ("vendor/a.py", "file", 1),
                    ("large.py", "file", code_graph.FILE_BYTES + 1),
                    ("link.py", "symlink", None),
                    ("unreadable.py", "file", 1),
                    ("generated.py", "file", 20),
                )
            )

        def read_many(self, paths, limit):
            values = {"main.py": b"pass", "generated.py": b"# @generated"}
            return ({p: values[p] for p in paths if p in values}, {"unreadable.py": "binary"})

    monkeypatch.setattr(code_graph, "SourceTree", Tree)
    stats = code_graph.export_snapshot(tmp_path, "a" * 40, tmp_path / "snapshot")
    assert (
        stats.code_files,
        stats.omitted.secret,
        stats.omitted.generated,
        stats.omitted.too_large,
        stats.omitted.link,
        stats.omitted.unreadable,
    ) == (1, 1, 2, 1, 1, 1)
    graph = b'{"nodes":[],"links":[]}'
    image = "sha256:" + "b" * 64
    monkeypatch.setattr(code_graph, "_check_image", lambda *_: None)
    monkeypatch.setattr(
        code_graph,
        "_run_box",
        lambda *args, **kwargs: (
            0,
            graph if args[3] == "update" else b"no tests found exercising x\n",
            False,
        ),
    )
    metadata = code_graph.build(tmp_path, tmp_path, "repo", "a" * 40, install="test", image=image)
    assert metadata.omitted == stats.omitted
    result = code_graph.query(tmp_path, tmp_path, "repo", "a" * 40, "tests", "x", install="test")
    assert result.state == "none_found" and result.incomplete


def test_different_tool_version_does_not_reuse_cache_or_same_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aegisflow.runtime import code_graph

    graph = b'{"nodes":[],"links":[]}'
    image = "sha256:" + "b" * 64
    store = code_graph.GraphStore(tmp_path)
    monkeypatch.setattr(code_graph, "TOOL_VERSION", "old")
    store.publish("repo", "a" * 40, graph, image=image, files=1, duration=1)
    monkeypatch.setattr(code_graph, "TOOL_VERSION", "0.9.138")
    monkeypatch.setattr(
        code_graph,
        "export_snapshot",
        lambda *_: code_graph.SnapshotStats(code_files=1, omitted=code_graph.OmittedFiles()),
    )
    monkeypatch.setattr(code_graph, "_check_image", lambda *_: None)
    seen = []

    def run(*args, **kwargs):
        seen.append(kwargs.get("graph"))
        return 0, graph, False

    monkeypatch.setattr(code_graph, "_run_box", run)
    code_graph.build(tmp_path, tmp_path, "repo", "b" * 40, install="test", image=image)
    result = code_graph.build(
        tmp_path, tmp_path, "repo", "a" * 40, install="test", image=image, previous_commit="a" * 40
    )
    assert seen == [None, None]
    assert result.tool_version == "0.9.138"


def test_generated_and_links_alone_do_not_mark_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aegisflow.runtime import code_graph

    graph = b'{"nodes":[],"links":[]}'
    code_graph.GraphStore(tmp_path).publish(
        "repo",
        "a" * 40,
        graph,
        image="sha256:" + "b" * 64,
        files=1,
        duration=1,
        omitted=code_graph.OmittedFiles(generated=1, link=1),
    )
    monkeypatch.setattr(code_graph, "_check_image", lambda *_: None)
    monkeypatch.setattr(
        code_graph,
        "export_snapshot",
        lambda *_: code_graph.SnapshotStats(code_files=1, omitted=code_graph.OmittedFiles()),
    )
    monkeypatch.setattr(
        code_graph, "_run_box", lambda *args, **kwargs: (0, b"no tests found exercising x\n", False)
    )
    assert not code_graph.query(tmp_path, tmp_path, "repo", "a" * 40, "tests", "x", install="test").incomplete


def test_snapshot_counts_unrepresentable_paths_as_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aegisflow.runtime import code_graph

    class Tree:
        ignored = 2

        def __init__(self, repo, commit):
            pass

        def paths(self):
            return ()

    monkeypatch.setattr(code_graph, "SourceTree", Tree)
    stats = code_graph.export_snapshot(tmp_path, "a" * 40, tmp_path / "snapshot")
    assert stats.omitted.unreadable == 2


def test_outline_exact_path_filters_graphify_basename_matches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aegisflow.runtime import code_graph

    graph = (
        b'{"nodes":[{"source_file":"app/[id]/page.tsx"},{"source_file":"app/(main)/page.tsx"}],"links":[]}'
    )
    code_graph.GraphStore(tmp_path).publish(
        "repo", "a" * 40, graph, image="sha256:" + "b" * 64, files=2, duration=1
    )
    monkeypatch.setattr(code_graph, "_check_image", lambda *_: None)
    monkeypatch.setattr(
        code_graph,
        "export_snapshot",
        lambda *_: code_graph.SnapshotStats(code_files=2, omitted=code_graph.OmittedFiles()),
    )
    monkeypatch.setattr(
        code_graph,
        "_run_box",
        lambda *args, **kwargs: (
            0,
            b"app/[id]/page.tsx:1  function first()\napp/(main)/page.tsx:2  function second()\n",
            False,
        ),
    )
    result = code_graph.query(
        tmp_path, tmp_path, "repo", "a" * 40, "outline", "app/[id]/page.tsx", install="test"
    )
    assert result.state == "found"
    assert [(item.path, item.line) for item in result.items] == [("app/[id]/page.tsx", 1)]


def test_snapshot_salvages_readable_files_when_batch_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from aegisflow.context.source_tree import SourceRejected
    from aegisflow.runtime import code_graph

    class Tree:
        def __init__(self, repo, commit):
            pass

        def paths(self):
            return (
                SimpleNamespace(path="good.py", kind="file", size=4),
                SimpleNamespace(path="bad.py", kind="file", size=4),
            )

        def read_many(self, paths, limit):
            if "bad.py" in paths:
                raise SourceRejected("git_failed")
            return ({"good.py": b"pass"}, {})

    monkeypatch.setattr(code_graph, "SourceTree", Tree)
    snapshot = tmp_path / "snapshot"
    stats = code_graph.export_snapshot(tmp_path, "a" * 40, snapshot)
    assert stats.code_files == 1 and stats.omitted.unreadable == 1
    assert (snapshot / "good.py").read_bytes() == b"pass"


def test_same_commit_from_different_image_is_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aegisflow.runtime import code_graph

    graph = b'{"nodes":[],"links":[]}'
    old = "sha256:" + "a" * 64
    new = "sha256:" + "b" * 64
    store = code_graph.GraphStore(tmp_path)
    store.publish("repo", "a" * 40, graph, image=old, files=1, duration=1)
    monkeypatch.setattr(code_graph, "_check_image", lambda *_: None)
    monkeypatch.setattr(
        code_graph,
        "export_snapshot",
        lambda *_: code_graph.SnapshotStats(code_files=1, omitted=code_graph.OmittedFiles()),
    )
    seen = []

    def run(*args, **kwargs):
        seen.append(kwargs.get("graph"))
        return 0, graph, False

    monkeypatch.setattr(code_graph, "_run_box", run)
    result = code_graph.build(
        tmp_path, tmp_path, "repo", "a" * 40, install="test", image=new, previous_commit="a" * 40
    )
    assert seen == [None]
    assert result.image_digest == new
    stored = store.read("repo", "a" * 40)
    assert stored is not None and stored[0].image_digest == new


def test_symbol_names_accept_dollar_and_paths_reject_option_prefix(tmp_path: Path) -> None:
    image = "sha256:" + "a" * 64
    assert "$state" in container_args("test", image, tmp_path, "def", "$state")
    for kind in ("outline", "importers"):
        with pytest.raises(GraphError, match="invalid_name"):
            container_args("test", image, tmp_path, kind, "-option.ts")


def test_legacy_graph_without_omission_counts_is_not_cached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aegisflow.runtime import code_graph

    graph = b'{"nodes":[],"links":[]}'
    image = "sha256:" + "b" * 64
    code_graph.GraphStore(tmp_path).publish(
        "repo", "a" * 40, graph, image=image, files=1, duration=1, omitted=None
    )
    monkeypatch.setattr(code_graph, "_check_image", lambda *_: None)
    monkeypatch.setattr(
        code_graph,
        "export_snapshot",
        lambda *_: code_graph.SnapshotStats(code_files=1, omitted=code_graph.OmittedFiles()),
    )
    seen = []

    def run(*args, **kwargs):
        seen.append(kwargs.get("graph"))
        return 0, graph, False

    monkeypatch.setattr(code_graph, "_run_box", run)
    code_graph.build(tmp_path, tmp_path, "repo", "b" * 40, install="test", image=image)
    assert seen == [None]


def test_store_detects_changed_content_of_the_same_length(tmp_path: Path) -> None:
    from aegisflow.runtime.code_graph import GraphStore

    store = GraphStore(tmp_path)
    graph = b'{"nodes":[{"id":"a"}],"links":[]}'
    store.publish("repo", "a" * 40, graph, image="sha256:" + "b" * 64, files=1, duration=1)
    path = store.path("repo", "a" * 40)
    path.write_bytes(path.read_bytes().replace(b'"id":"a"', b'"id":"z"'))
    with pytest.raises(GraphError, match="graph_corrupt"):
        store.read("repo", "a" * 40)


def test_missing_commit_real_git_has_distinct_code(tmp_path):
    import subprocess

    from aegisflow.runtime.code_graph import export_snapshot

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "--bare", "--quiet", str(repo)], check=True)
    with pytest.raises(GraphError, match="^commit_missing$"):
        export_snapshot(repo, "a" * 40, tmp_path / "snapshot")
    with pytest.raises(GraphError) as error:
        export_snapshot(tmp_path / "not-a-repository", "a" * 40, tmp_path / "other")
    assert error.value.code != "commit_missing"


@pytest.mark.parametrize("filename", ["graph_trial.py", "graph_audit.py"])
def test_manual_graph_scripts_require_explicit_image(monkeypatch, filename):
    import runpy

    path = Path(__file__).parent / filename
    monkeypatch.setenv("YUCREW_GRAPH_TEST_IMAGE", "sample-image")
    assert runpy.run_path(str(path))["IMAGE"] == "sample-image"
    monkeypatch.delenv("YUCREW_GRAPH_TEST_IMAGE")
    with pytest.raises(KeyError, match="YUCREW_GRAPH_TEST_IMAGE"):
        runpy.run_path(str(path))


def test_git_probe_with_stderr_is_not_confirmed_missing(tmp_path, monkeypatch):
    from subprocess import CompletedProcess

    from aegisflow.runtime import code_graph

    sha = "a" * 40
    calls = []

    def run(*args, **kwargs):
        calls.append(True)
        if len(calls) == 1:
            return CompletedProcess(
                args, 0, stdout=(sha + "^{commit} missing\n").encode(), stderr=b"git failure"
            )
        return CompletedProcess(args, 128, stdout=b"", stderr=b"git failure")

    monkeypatch.setattr(code_graph.subprocess, "run", run)
    assert not code_graph._commit_absent(tmp_path, sha)
