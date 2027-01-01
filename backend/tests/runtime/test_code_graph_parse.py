"""Hộp parser nhận lô nguồn, không mount repository."""

import json
import subprocess

from aegisflow.runtime import code_graph

IMAGE = "sha256:" + "a" * 64


def test_parse_batch_is_closed_and_removed(monkeypatch):
    calls = []

    def run(args, **kwargs):
        calls.append((args, kwargs))
        if args[:2] == ("docker", "start"):
            assert json.loads(kwargs["input"])[0][0] == "typescript"
            return subprocess.CompletedProcess(args, 0, b'[{"kind":"program","text":null,"line":1},null]')
        return subprocess.CompletedProcess(args, 0, b"")

    monkeypatch.setattr(code_graph.subprocess, "run", run)
    result = code_graph.parse_sources(
        (("typescript", b"export {}"), ("rust", b"invalid")), install="parse-test", image=IMAGE
    )
    assert result[0] is not None and result[1] is None
    args = calls[0][0]
    assert "--mount" not in args
    assert "--read-only" in args
    assert args[args.index("--network") + 1] == "none"
    assert "aegisflow.install=parse-test" in args
    assert tuple(calls[-1][0][:3]) == ("docker", "rm", "-f")
    assert len([a for a, _ in calls if a[:2] == ("docker", "create")]) == 1


def test_parse_failure_and_stop_are_unavailable(monkeypatch):
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 1, b"")

    monkeypatch.setattr(code_graph.subprocess, "run", run)
    assert code_graph.parse_sources((("rust", b"a"),), install="parse-test", image=IMAGE) == (None,)
    assert code_graph.parse_sources(
        (("rust", b"a"),), install="parse-test", image=IMAGE, stop=lambda: True
    ) == (None,)
    assert len(calls) == 1


def test_parse_timeout_cleans_box(monkeypatch):
    calls = []

    def run(args, **kwargs):
        calls.append(tuple(args))
        if tuple(args[:2]) == ("docker", "start"):
            raise subprocess.TimeoutExpired(args, 0.01)
        return subprocess.CompletedProcess(args, 0, b"")

    monkeypatch.setattr(code_graph.subprocess, "run", run)
    assert code_graph.parse_sources(
        (("rust", b"a"),), install="parse-test", image=IMAGE, deadline_s=0.01
    ) == (None,)
    assert calls[-1][:3] == ("docker", "rm", "-f")


def test_parse_limits_start_no_box(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Không mở hộp khi vượt hạn mức")

    monkeypatch.setattr(code_graph.subprocess, "run", forbidden)
    assert (
        code_graph.parse_sources((("rust", b"a"),) * 513, install="parse-test", image=IMAGE) == (None,) * 513
    )
    assert code_graph.parse_sources((("rust", b"a"),), install="parse-test", image=IMAGE, deadline_s=0) == (
        None,
    )
    assert code_graph.parse_sources(
        (("rust", b"a" * (8 * 1024 * 1024 + 1)),), install="parse-test", image=IMAGE
    ) == (None,)


def test_non_utf8_fails_alone(monkeypatch):
    def run(*args, **kwargs):
        sources = json.loads(kwargs["graph"])
        assert len(sources) == 2
        return 0, b'[null,{"kind":"program","text":null,"line":1}]', False

    monkeypatch.setattr(code_graph, "_run_box", run)
    result = code_graph.parse_sources(
        (("rust", bytes([255])), ("rust", b"pub fn run() {}")), install="parse-test", image=IMAGE
    )
    assert result[0] is None
    assert result[1] is not None


def test_real_batch_keeps_other_sources_on_failure():
    import os

    import pytest

    configured = os.environ.get("YUCREW_GRAPH_TEST_IMAGE")
    if not configured:
        pytest.skip("Cần YUCREW_GRAPH_TEST_IMAGE để kiểm grammar thật trong hộp Docker")
    image = subprocess.check_output(
        ["docker", "image", "inspect", "--format", "{{.Id}}", configured], text=True
    ).strip()
    result = code_graph.parse_sources(
        (("unsupported", b"x"), ("rust", b"pub fn run() {}"), ("typescript", b" " * (1024 * 1024 + 1))),
        install="impact-parser-tests",
        image=image,
    )
    assert result[0] is None
    assert result[1] is not None and not result[1].error
    assert result[2] is not None and result[2].failure == "parser_limit"


def test_real_generated_api_fits_parser_budget():
    import os
    from pathlib import Path

    import pytest

    configured = os.environ.get("YUCREW_GRAPH_TEST_IMAGE")
    if not configured:
        pytest.skip("Cần YUCREW_GRAPH_TEST_IMAGE để kiểm grammar thật trong hộp Docker")
    image = subprocess.check_output(
        ["docker", "image", "inspect", "--format", "{{.Id}}", configured], text=True
    ).strip()
    source = Path("web/src/generated/api.ts").read_bytes()
    result = code_graph.parse_sources((("typescript", source),), install="impact-parser-tests", image=image)
    assert result[0] is not None and result[0].failure is None

    def count(node):
        return 1 + sum(count(c) for c in node.children)

    assert count(result[0]) > 50000


def test_invalid_tree_isolated_from_other_sources(monkeypatch):
    def box(*args, **kwargs):
        return (
            0,
            json.dumps(
                [
                    {"kind": "program", "text": None, "line": 1, "extra": True},
                    {
                        "kind": "program",
                        "text": None,
                        "line": 1,
                        "children": [{"kind": 42, "text": None, "line": 2}],
                    },
                    {"kind": "program", "text": None, "line": 1},
                ]
            ).encode(),
            False,
        )

    monkeypatch.setattr(code_graph, "_run_box", box)
    result = code_graph.parse_sources((("typescript", b"a"),) * 3, install="parse-test", image=IMAGE)
    assert result[0:2] == (None, None)
    assert result[2] is not None and result[2].children == ()
