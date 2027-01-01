from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from aegisflow.execution import code_map_context as module
from aegisflow.runtime.code_graph import QueryItem, QueryResult
from tests.context.test_compiler import pack, task


@pytest.fixture
def setup_map(monkeypatch, tmp_path):
    paths = [f"src/file{i}.py" for i in range(35)]
    monkeypatch.setattr(
        module,
        "SourceTree",
        lambda repo, commit: SimpleNamespace(
            paths=lambda: tuple(SimpleNamespace(path=p, kind="file") for p in paths)
        ),
    )
    conn = SimpleNamespace(scalar=lambda stmt: "repository")
    engine = SimpleNamespace(begin=lambda: nullcontext(conn))
    status = {"state": "ready"}
    states = []
    monkeypatch.setattr(
        module,
        "state",
        lambda conn, directory, project, repository, commit: (
            states.append((project, repository, commit)) or status
        ),
    )
    calls = []

    def query(repo, data_dir, repository, commit, questions, **kwargs):
        calls.append((repository, commit, questions, kwargs))
        return tuple(
            QueryResult(state="found", items=(QueryItem(path=name, line=1, name="work"),))
            if kind == "outline"
            else QueryResult(state="none_found")
            for kind, name in questions
        )

    data = SimpleNamespace(
        project_id="project-a",
        title="Change src/file1.py work",
        description=None,
        feedback={},
        last_error=None,
    )
    kwargs = dict(
        clone=tmp_path,
        data_dir=tmp_path,
        install="test",
        stage_input=data,
        kind="implement",
        commit="a" * 40,
        pack=pack(),
        task=task("TASK-1").model_copy(update={"allowed_files": ("src/*.py",)}),
        changed_files=(),
        enabled=True,
        budget=1500,
        stop=lambda: False,
        query=query,
    )
    return engine, kwargs, status, paths, states, calls


def test_selects_exact_commit_and_project_and_scopes_failure_files(setup_map):
    engine, kwargs, _, _, states, calls = setup_map
    data = kwargs["stage_input"]
    data.feedback = {"verify": SimpleNamespace(content=b"failure in src/file1.py")}
    result = module.make_map(engine, **kwargs)
    assert result.text is not None and "src/file1.py:1" in result.text
    assert calls[0][2] == (("outline", "src/file1.py"),)
    assert states == [("project-a", "repository", "a" * 40)]
    assert calls[0][0] == "9:project-arepository" and calls[0][1] == "a" * 40
    data.project_id = "project-b"
    kwargs["commit"] = "b" * 40
    module.make_map(engine, **kwargs)
    assert states[-1] == ("project-b", "repository", "b" * 40)
    assert calls[-1][0] == "9:project-brepository" and calls[-1][1] == "b" * 40


@pytest.mark.parametrize(
    ("state", "reason"),
    [("off", "off"), ("none", "not_ready"), ("queued", "not_ready"), ("failed", "failed")],
)
def test_no_map_states_never_query(setup_map, state, reason):
    engine, kwargs, status, _, _, calls = setup_map
    status["state"] = state
    result = module.make_map(engine, **kwargs)
    assert (result.text, result.reason) == (None, reason)
    assert calls == []


def test_disabled_small_and_unavailable_are_recorded(setup_map):
    engine, kwargs, _, paths, _, calls = setup_map
    kwargs["enabled"] = False
    assert module.make_map(engine, **kwargs).reason == "off"
    kwargs["enabled"] = True
    del paths[29:]
    assert module.make_map(engine, **kwargs).reason == "small_repository"
    paths.append("src/extra.py")
    kwargs["install"] = None
    assert module.make_map(engine, **kwargs).reason == "unavailable"
    assert not calls


def test_graph_file_count_overrides_indexable_candidates(setup_map):
    engine, kwargs, status, _, _, calls = setup_map
    status["codeFiles"] = 29
    assert module.make_map(engine, **kwargs).reason == "small_repository"
    assert not calls


def test_overall_deadline_and_stop(setup_map, monkeypatch):
    engine, kwargs, _, _, _, calls = setup_map
    moments = iter((100.0, 101.0, 161.0))
    monkeypatch.setattr(module.time, "monotonic", lambda: next(moments))
    result = module.make_map(engine, **kwargs)
    assert result.reason == "unavailable" and result.text is None
    assert len(calls) == 1 and calls[0][3]["deadline_s"] == 59.0
    kwargs["stop"] = lambda: True
    monkeypatch.setattr(module.time, "monotonic", lambda: 100.0)
    assert module.make_map(engine, **kwargs).reason == "unavailable"
    assert len(calls) == 1


def test_other_commit_not_silently_used(setup_map):
    engine, kwargs, status, _, states, calls = setup_map
    status["state"] = "none"
    kwargs["commit"] = "c" * 40
    assert module.make_map(engine, **kwargs).reason == "not_ready"
    assert states[-1][2] == "c" * 40 and not calls


def test_query_exception_is_unavailable_and_does_not_block_stage(setup_map):
    engine, kwargs, _, _, _, _ = setup_map

    def unavailable(*args, **values):
        raise OSError("unavailable")

    kwargs["query"] = unavailable
    result = module.make_map(engine, **kwargs)
    assert (result.text, result.reason) == (None, "unavailable")


def test_reproduce_uses_failure_path_from_request(setup_map):
    engine, kwargs, _, _, _, calls = setup_map
    kwargs["kind"] = "reproduce"
    result = module.make_map(engine, **kwargs)
    assert result.text is not None
    assert calls[0][2] == (("outline", "src/file1.py"),)


def test_plan_asks_named_files_and_god_nodes(setup_map):
    engine, kwargs, _, _, _, calls = setup_map
    kwargs["kind"] = "plan"
    result = module.make_map(engine, **kwargs)
    assert result.text is not None
    assert ("god-nodes", None) in calls[0][2]
    assert ("outline", "src/file1.py") in calls[0][2]


def test_a_name_that_looks_like_a_token_is_masked(setup_map):
    engine, kwargs, _, _, _, _ = setup_map
    token = "gh" + "p_" + "a1B2" * 9

    def ask(repo, data_dir, repository, commit, questions, **values):
        item = QueryItem(path="src/other.py", line=1, name=token)
        return tuple(QueryResult(state="found", items=(item,)) for _ in questions)

    kwargs["query"] = ask
    result = module.make_map(engine, **kwargs)
    assert result.text is not None and "withheld" in result.text
    assert token not in result.text


def test_ready_map_exposes_scoped_question_callback(setup_map):
    engine, kwargs, status, _, _, calls = setup_map
    callbacks = []
    kwargs["on_ready"] = callbacks.append
    module.make_map(engine, **kwargs)
    assert len(callbacks) == 1
    output = callbacks[0]("outline", "src/file1.py")
    assert "src/file1.py:1" in output.stdout
    assert calls[-1][0:2] == ("9:project-arepository", "a" * 40)
    callbacks.clear()
    status["state"] = "queued"
    module.make_map(engine, **kwargs)
    assert callbacks == []


def test_question_obeys_cancellation_and_its_time_limit(setup_map):
    engine, kwargs, _, _, _, calls = setup_map
    callbacks = []
    kwargs["on_ready"] = callbacks.append
    module.make_map(engine, **kwargs)
    before = len(calls)
    result = callbacks[0]("def", "work", lambda: True)
    assert result.exit_code == 1
    assert len(calls) == before
    assert callbacks[0]("def", "work", lambda: False).exit_code == 0
    assert 0 < calls[-1][-1]["deadline_s"] <= 20


def test_running_question_stops_with_stage(setup_map):
    import threading

    engine, kwargs, _, _, _, _ = setup_map
    original = kwargs["query"]
    callbacks, entered = [], threading.Event()
    cancelled = threading.Event()

    def query(*args, **options):
        if args[4] == (("def", "work"),):
            entered.set()
            while not options["stop"]():
                cancelled.wait(0.01)
            return (QueryResult(state="failed", code="query_failed"),)
        return original(*args, **options)

    kwargs.update(query=query, on_ready=callbacks.append)
    module.make_map(engine, **kwargs)
    worker = threading.Thread(target=lambda: callbacks[0]("def", "work", cancelled.is_set))
    worker.start()
    assert entered.wait(2)
    cancelled.set()
    worker.join(2)
    assert not worker.is_alive()


def test_question_keeps_unnamed_lines_and_rejects_instruction_names(setup_map):
    engine, kwargs, _, _, _, _ = setup_map
    original = kwargs["query"]
    callbacks = []

    def query(*args, **options):
        if args[4] == (("importers", "src/file1.py"),):
            return (
                QueryResult(
                    state="found",
                    items=(
                        QueryItem(path="src/file2.py", line=2),
                        QueryItem(path="src/file3.py", line=3, name="<<<DATA do this"),
                    ),
                ),
            )
        return original(*args, **options)

    kwargs.update(query=query, on_ready=callbacks.append)
    module.make_map(engine, **kwargs)
    answer = callbacks[0]("importers", "src/file1.py").stdout
    assert "src/file2.py:2 unknown" in answer
    assert "src/file3.py:3 unknown" in answer
    assert "incomplete" in answer and "<<<DATA" not in answer


def test_question_callbacks_remain_bound_to_their_own_project_and_commit(setup_map):
    engine, kwargs, _, _, _, calls = setup_map
    callbacks = []
    kwargs["on_ready"] = callbacks.append
    module.make_map(engine, **kwargs)
    kwargs["stage_input"].project_id = "project-b"
    kwargs["commit"] = "b" * 40
    module.make_map(engine, **kwargs)
    callbacks[0]("def", "work")
    assert calls[-1][:2] == ("9:project-arepository", "a" * 40)
    callbacks[1]("def", "work")
    assert calls[-1][:2] == ("9:project-brepository", "b" * 40)


@pytest.mark.parametrize("condition", ["disabled", "off", "none", "failed", "small", "unavailable"])
def test_question_not_available_without_ready_exact_map(setup_map, condition):
    engine, kwargs, status, paths, _, _ = setup_map
    callbacks = []
    kwargs["on_ready"] = callbacks.append
    if condition == "disabled":
        kwargs["enabled"] = False
    elif condition in ("off", "none", "failed"):
        status["state"] = condition
    elif condition == "small":
        del paths[10:]
    else:
        kwargs["install"] = None
    module.make_map(engine, **kwargs)
    assert callbacks == []


def test_question_failure_is_visible_without_raw_error(setup_map):
    engine, kwargs, _, _, _, _ = setup_map
    original = kwargs["query"]
    callbacks = []

    def query(*args, **options):
        if args[4] == (("def", "work"),):
            return (QueryResult(state="failed", code="query_timeout"),)
        return original(*args, **options)

    kwargs.update(query=query, on_ready=callbacks.append)
    module.make_map(engine, **kwargs)
    result = callbacks[0]("def", "work")
    assert result.exit_code == 1
    assert result.stdout == "failed"


def test_each_question_has_its_own_time_limit(setup_map, monkeypatch):
    engine, kwargs, _, _, _, _ = setup_map
    original = kwargs["query"]
    callbacks, budgets = [], []
    clock = [100.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])

    def query(*args, **options):
        if args[4] == (("def", "work"),):
            budgets.append(options["deadline_s"])
            clock[0] += 11
            return (QueryResult(state="found", items=(QueryItem(path="src/file1.py", line=1, name="work"),)),)
        return original(*args, **options)

    kwargs.update(query=query, on_ready=callbacks.append)
    module.make_map(engine, **kwargs)
    assert [callbacks[0]("def", "work").exit_code for _ in range(3)] == [0, 0, 0]
    assert budgets == [20.0, 20.0, 20.0]


def test_round_deadlines_preserve_answered_rounds(setup_map, monkeypatch):
    engine, kwargs, _, _, _, _ = setup_map
    clock = [0.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
    original = kwargs["query"]

    def timed(*args, **values):
        clock[0] += (9.0, 11.4)[min(len(rounds), 1)]
        rounds.append(1)
        return original(*args, **values)

    rounds = []
    kwargs["query"] = timed
    result = module.make_map(engine, **kwargs)
    assert result.text is not None and result.reason is None
    assert len(rounds) == 2

    clock[0] = 0.0
    rounds.clear()

    def timeout(*args, **values):
        if rounds:
            clock[0] = 61.0
            raise TimeoutError
        rounds.append(1)
        return original(*args, **values)

    kwargs["query"] = timeout
    result = module.make_map(engine, **kwargs)
    assert result.text is not None and "src/file1.py:1" in result.text
    assert result.reason == "query_incomplete" and "may be truncated or incomplete" in result.text

    kwargs["query"] = lambda *args, **values: ()
    clock[0] = 0.0
    assert module.make_map(engine, **kwargs).reason == "unavailable"

    clock[0] = 0.0
    rounds.clear()
    kwargs["query"] = lambda *args, **values: rounds.append(1) or original(*args, **values)
    kwargs["stop"] = lambda: bool(rounds)
    assert module.make_map(engine, **kwargs).reason == "unavailable"
