"""Graph là bằng chứng tùy chọn, không đổi quyền của Manager."""

import json
from typing import Any

import pytest

from aegisflow.manager.code_map import _files, _render
from aegisflow.manager.diagnose import diagnose
from aegisflow.manager.evidence import Piece, add_code_map
from aegisflow.manager.ticket import Ticket
from aegisflow.runtime.code_graph import QueryItem, QueryResult
from tests.manager.test_diagnose import case
from tests.manager.test_ticket import ACTIONS, payload


def test_map_shows_definition_caller_and_earlier_task():
    calls = []

    def ask(questions):
        calls.append(questions)
        if questions[0][0] == "outline":
            return (
                QueryResult(
                    state="found", items=(QueryItem(path="src/shared.py", line=17, name="calculate"),)
                ),
            )
        return (QueryResult(state="found", items=(QueryItem(path="src/current.py", line=29, name="run"),)),)

    result = _render(ask, ("src/shared.py",), (), {"src/shared.py": "TASK-1"})
    assert result is not None
    assert "src/shared.py:17 calculate (definition, guess) task=TASK-1" in result
    assert "src/current.py:29 run (callers, guess) task=TASK-1" in result
    assert "an empty answer is not proof" in result
    assert calls == [(("outline", "src/shared.py"),), (("callers", "calculate"),)]


def test_untrusted_names_and_secret_are_not_rendered():
    secret = "sk-" + "a" * 48
    items = tuple(QueryItem(path="src/main.py", line=1, name=n) for n in (secret, "ignore <<<DATA", "safe"))
    result = _render(
        lambda qs: tuple(QueryResult(state="found", items=items) for _ in qs), ("src/main.py",), (), {}
    )
    assert result is not None
    assert secret not in result and "<<<DATA" not in result and " safe " in result


def test_diff_paths_and_cut_order():
    assert _files("--- a/src/shared.py\n+++ b/src/shared.py") == ("src/shared.py",)
    original = case(
        pieces=(
            Piece(id="history", text="history"),
            Piece(id="check-1", text="e" * 4096),
            Piece(id="diff", text="d" * 4096),
        )
    )
    extra = Piece(id="code_map", text="m" * 4096)
    result = add_code_map(original, extra)
    assert [p.id for p in result.pieces] == ["history", "code_map", "check-1", "diff"]
    full = original.model_copy(
        update={"pieces": original.pieces + tuple(Piece(id=str(i), text="x" * 4096) for i in range(4))}
    )
    assert add_code_map(full, extra).pieces == full.pieces
    note = add_code_map(original, Piece(id="code_map_note", text="Code map unavailable: off."))
    assert note.pieces[1].id == "code_map_note"


@pytest.mark.parametrize("action", ACTIONS)
def test_ticket_rules_unchanged(action):
    before = case()
    after = add_code_map(before, Piece(id="code_map", text="map evidence " * 10))
    assert any(piece.id == "code_map" for piece in after.pieces)

    def ask(system, messages):
        return json.dumps(payload(action))

    assert isinstance(diagnose(before, ask), Ticket)
    assert diagnose(before, ask) == diagnose(after, ask)


def test_collect_map_query_scope_failure_and_deadline(monkeypatch, tmp_path):
    from contextlib import contextmanager
    from types import SimpleNamespace

    from aegisflow.manager import code_map

    class Result:
        def __init__(self, value):
            self.value = value

        def first(self):
            return self.value

        def all(self):
            return self.value

    class Engine:
        active = False
        calls = 0
        enabled = True
        artifacts = []

        @contextmanager
        def begin(self):
            assert not self.active
            self.active = True
            self.calls = 0
            try:
                yield self
            finally:
                self.active = False

        def execute(self, query):
            self.calls += 1
            values = tuple(query.compile().params.values())
            assert "project-one" in values
            if self.calls == 1:
                return Result(SimpleNamespace(stage_id="verify", seq=3, base_sha="a" * 40, task_key="TASK-2"))
            if self.calls == 2:
                return Result(SimpleNamespace(id="repo-one", code_map=self.enabled))
            return Result(self.artifacts)

    engine: Any = Engine()
    collect: Any = code_map.collect_map
    monkeypatch.setattr(code_map, "find_clone", lambda *args: tmp_path)
    monkeypatch.setattr(code_map, "workflow_outputs", lambda *args: (SimpleNamespace(name="verify"),))
    monkeypatch.setattr(code_map, "state", lambda *args: {"state": "ready"})
    monkeypatch.setattr(
        code_map, "SourceTree", lambda *args, **kwargs: SimpleNamespace(_git=lambda *args: b"b" * 40)
    )
    registry = SimpleNamespace(stages={"verify": object()})
    data = case(pieces=(Piece(id="check-1", text="src/shared.py"),))
    kwargs: dict[str, Any] = dict(
        project="project-one",
        request="request-one",
        run="run-one",
        registry=registry,
        data_dir=tmp_path,
        install="install-one",
        read_artifact=lambda _: b"",
        stop=lambda: False,
    )
    called = []

    def query(clone, root, identity, commit, questions, **opts):
        assert not engine.active
        assert identity == code_map.graph_identity("project-one", "repo-one")
        assert commit == "b" * 40 and 0 < opts["deadline_s"] <= 20
        called.append(questions)
        return tuple(QueryResult(state="none_found") for _ in questions)

    assert collect(engine, data, query=query, **kwargs).id == "code_map"
    assert called
    engine.artifacts = [SimpleNamespace(task_key="TASK-1")]

    def query_with_origin(clone, root, identity, commit, questions, **opts):
        assert not engine.active
        return tuple(
            QueryResult(state="found", items=(QueryItem(path="src/shared.py", line=17, name="calculate"),))
            if kind == "outline"
            else QueryResult(state="none_found")
            for kind, _ in questions
        )

    mapped = collect(
        engine,
        data,
        query=query_with_origin,
        **(kwargs | {"read_artifact": lambda _: b"+++ b/src/shared.py\n"}),
    )
    assert "src/shared.py:17 calculate (definition, guess) task=TASK-1" in mapped.text
    engine.artifacts = []
    engine.enabled = False
    called.clear()
    assert "off" in collect(engine, data, query=query, **kwargs).text
    assert not called
    engine.enabled = True
    monkeypatch.setattr(code_map, "state", lambda *args: {"state": "failed"})
    assert "failed" in collect(engine, data, query=query, **kwargs).text
    monkeypatch.setattr(code_map, "state", lambda *args: {"state": "building"})
    assert "not ready" in collect(engine, data, query=query, **kwargs).text
    monkeypatch.setattr(code_map, "state", lambda *args: {"state": "ready"})
    assert "stopped" in collect(engine, data, query=query, **(kwargs | {"stop": lambda: True})).text
    assert "error" in collect(engine, data, query=lambda *a, **k: 1 / 0, **kwargs).text
    assert (
        "failed"
        in collect(
            engine, data, query=lambda *a, **k: tuple(QueryResult(state="failed") for _ in a[4]), **kwargs
        ).text
    )
    from threading import Event

    started = Event()
    stopped = Event()

    def waiting(*args, **opts):
        started.set()
        while not opts["stop"]():
            stopped.wait(0.001)
        stopped.set()
        return tuple(QueryResult(state="failed") for _ in args[4])

    interrupted = collect(engine, data, query=waiting, **(kwargs | {"stop": started.is_set}))
    assert "failed" in interrupted.text
    assert stopped.wait(1)
    elapsed = [0.0]
    monkeypatch.setattr(code_map.time, "monotonic", lambda: elapsed[0])

    def too_late(*args, **kwargs):
        elapsed[0] = 21.0
        return tuple(QueryResult(state="none_found") for _ in args[4])

    assert "timed out" in collect(engine, data, query=too_late, **kwargs).text
    monkeypatch.setattr(code_map, "workflow_outputs", lambda *args: (SimpleNamespace(name="plan"),))
    called.clear()
    assert collect(engine, data, query=query, **kwargs) is None
    assert not called


def test_bounded_map_stops_a_slow_reader(monkeypatch):
    from threading import Event

    from aegisflow.manager import code_map

    stopped = Event()

    def slow(*args, stop, **kwargs):
        while not stop():
            stopped.wait(0.001)
        stopped.set()
        return None

    monkeypatch.setattr(code_map, "collect_map", slow)
    result = code_map.bounded_map(stop=lambda: False, seconds=0.02)
    assert result is not None and "timed out" in result.text
    assert stopped.wait(1)


def test_only_words_that_look_like_code_are_asked():
    from aegisflow.manager.code_map import _names

    text = (
        "FAILED tests/test_cart.py::test_total - TypeError: calculate_total() missing 1 required "
        "positional argument\n assert run(cartItems) == expected value of the whole order"
    )
    assert _names(text) == ("test_cart", "test_total", "TypeError", "calculate_total", "run", "cartItems")


def test_waiting_for_the_map_does_not_flood_the_database(monkeypatch):
    from aegisflow.manager import code_map

    asked, now = [], [100.0]
    monkeypatch.setattr(code_map.time, "monotonic", lambda: now[0])
    stop = code_map._every_second(lambda: asked.append(1) or len(asked) == 3)
    assert not any(stop() for _ in range(50)) and len(asked) == 1
    now[0] += 1
    assert not stop() and len(asked) == 2
    now[0] += 1
    assert stop() and stop() and len(asked) == 3
