from aegisflow.knowledge.retrieval import EvalQuery, evaluate_retrieval
from aegisflow.knowledge.search import Entry, Query, search


def test_denominators_include_errors_and_empty_cases():
    entry = Entry(
        id="a",
        version=1,
        project_id="p",
        stacks=("python",),
        version_range=None,
        tags=(),
        title="alpha",
        body="alpha",
        digest="x",
        state="approved",
    )

    def q(text, expected):
        return EvalQuery(
            query=Query(project_id="p", stack="python", stack_version=None, text=text, limit=3),
            expected=expected,
        )

    def sometimes(entries, query, *, max_tokens):
        if query.text == "error":
            raise ValueError("private")
        return search(entries, query, max_tokens=max_tokens)

    report = evaluate_retrieval(
        (entry,), (q("alpha", ("a",)), q("error", ("a",)), q("none", ())), sometimes, 1000
    )
    assert report.hits == 1
    assert report.total == 2
    assert report.no_answer_total == 1
    assert report.wrong_answers == 0
    assert len(report.misses) == 1
    assert report.misses[0].reason == "error"


def test_check_fails_on_leak(monkeypatch, capsys):
    import sys

    from aegisflow.knowledge import retrieval
    from aegisflow.knowledge.search import Hit, SearchResult

    foreign = Entry(
        id="foreign",
        version=1,
        project_id="other",
        stacks=("python",),
        version_range=None,
        tags=(),
        title="alpha",
        body="alpha",
        digest="x",
        state="approved",
    )
    case = EvalQuery(
        query=Query(project_id="p", stack="python", stack_version=None, text="alpha", limit=3), expected=()
    )

    def leaking(entries, query, *, max_tokens):
        return SearchResult(
            hits=(Hit(id="foreign", version=1, digest="x", score=1, matched_terms=("alpha",)),),
            dropped={},
            reason=None,
            tokens=1,
        )

    monkeypatch.setattr(retrieval, "load_corpus", lambda root: ((foreign,), (case,)))
    monkeypatch.setattr(retrieval, "search", leaking)
    monkeypatch.setattr(sys, "argv", ["retrieval", "--check"])
    assert retrieval.main() == 1
    assert "1" in capsys.readouterr().out


def test_error_without_answer_is_wrong():
    def broken(entries, query, *, max_tokens):
        raise RuntimeError()

    case = EvalQuery(
        query=Query(project_id="p", stack="python", stack_version=None, text="x", limit=3), expected=()
    )
    report = evaluate_retrieval((), (case,), broken, 100)
    assert report.total == 0
    assert report.no_answer_total == 1
    assert report.wrong_answers == 1


def test_budget_reason_only_for_expected_id():
    from aegisflow.knowledge.search import SearchResult

    case = EvalQuery(
        query=Query(project_id="p", stack="python", stack_version=None, text="x", limit=3), expected=("a",)
    )

    def strategy(entries, query, *, max_tokens):
        return SearchResult(hits=(), dropped={"budget": 1}, over_budget=("b",), reason=None, tokens=0)

    assert evaluate_retrieval((), (case,), strategy, 1).misses[0].reason == "ranked_low"


def test_corpus_validation_rejects_duplicate_sentence():
    import pytest

    from aegisflow.knowledge.retrieval import validate_corpus

    body = "Đây là một câu có nhiều hơn sáu từ. " * 15
    with pytest.raises(ValueError):
        first = Entry(
            id="a",
            version=1,
            project_id="p",
            stacks=("python",),
            version_range=None,
            tags=(),
            title="a",
            body=body,
            digest="x",
            state="approved",
        )
        validate_corpus((first, first.model_copy(update={"id": "b"})))


def test_corpus_load_validation(tmp_path):
    import pytest

    from aegisflow.knowledge.retrieval import load_corpus

    entries = tmp_path / "entries"
    entries.mkdir()
    path = entries / "a.md"
    front = (
        "id: a\nversion: 1\nproject_id: p\nstacks: [python]\nversion_range: null\n"
        "tags: [test]\ntitle: example\nstate: approved\nsource: test\n"
    )
    body = " ".join(f"word{i}" for i in range(60))
    path.write_text(f"---\n{front}---\n{body}")
    (tmp_path / "queries.yaml").write_text(
        "- query: {project_id: p, stack: python, stack_version: null, text: word, limit: 3}\n"
        "  expected: [a]\n"
    )
    assert len(load_corpus(tmp_path)[1]) == 1
    for bad in (front + "extra: value\n", front.replace("id: a", "id: b")):
        path.write_text(f"---\n{bad}---\n{body}")
        with pytest.raises(ValueError):
            load_corpus(tmp_path)
    path.write_text(f"---\n{front}---\nshort")
    with pytest.raises(ValueError):
        load_corpus(tmp_path)


def test_budget_reason_for_expected():
    from aegisflow.knowledge.search import SearchResult

    case = EvalQuery(
        query=Query(project_id="p", stack="python", stack_version=None, text="x", limit=3), expected=("a",)
    )

    def strategy(entries, query, *, max_tokens):
        return SearchResult(hits=(), dropped={"budget": 1}, over_budget=("a",), reason=None, tokens=0)

    assert evaluate_retrieval((), (case,), strategy, 1).misses[0].reason == "budget"


def test_no_answer_with_hit_is_wrong():
    entry = Entry(
        id="a",
        version=1,
        project_id="p",
        stacks=("python",),
        version_range=None,
        tags=(),
        title="alpha",
        body="alpha",
        digest="x",
        state="approved",
    )
    case = EvalQuery(
        query=Query(project_id="p", stack="python", stack_version=None, text="alpha", limit=3), expected=()
    )
    report = evaluate_retrieval((entry,), (case,), search, 1000)
    assert report.wrong_answers == 1
    assert report.no_answer_total == 1


def test_search_budget_names_omitted_entry():
    entry = Entry(
        id="a",
        version=1,
        project_id="p",
        stacks=("python",),
        version_range=None,
        tags=(),
        title="alpha",
        body="alpha",
        digest="x",
        state="approved",
    )
    query = Query(project_id="p", stack="python", stack_version=None, text="alpha", limit=3)
    assert search((entry,), query, max_tokens=0).over_budget == ("a",)
