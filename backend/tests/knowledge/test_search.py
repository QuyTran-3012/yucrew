from aegisflow.knowledge.search import Entry, Query, search


def entry(**changes):
    data = dict(
        id="one",
        version=1,
        project_id="p",
        stacks=("python",),
        version_range=None,
        tags=("user_id",),
        title="Kiểm tra getUserById",
        body="Quyền người dùng PATCH /api/v1/users",
        digest="abc",
        state="approved",
    )
    return Entry.model_validate(data | changes)


def query(**changes):
    return Query.model_validate(
        dict(project_id="p", stack="python", stack_version="3.12", text="quyen nguoi dung", limit=3) | changes
    )


def test_scope_and_private_statistics():
    base = search((entry(),), query(), max_tokens=1000)
    foreign = tuple(entry(id=f"foreign-{i}", project_id="other") for i in range(100))
    assert search((entry(), *foreign), query(), max_tokens=1000) == base
    for change in (
        dict(project_id="other"),
        dict(stacks=("rust",)),
        dict(state="revoked"),
        dict(version_range=("1", "2")),
    ):
        assert not search((entry(**change),), query(), max_tokens=1000).hits
    assert search((entry(project_id=None),), query(), max_tokens=1000).hits
    result = search((entry(version_range=("3", "4")),), query(stack_version=None), max_tokens=1000)
    assert result.dropped["version_unknown"] == 1


def test_text_identifiers_budget_ties_and_no_match():
    for text in ("quyền người dùng", "quyen nguoi dung", "getUserById", "user_id", "/api/v1/users"):
        assert search((entry(),), query(text=text), max_tokens=1000).hits
    result = search((entry(id="b"), entry(id="a")), query(), max_tokens=1000)
    assert [hit.id for hit in result.hits] == ["a", "b"]
    assert search((entry(),), query(), max_tokens=0).dropped["budget"] == 1
    assert search((entry(),), query(text="zzzz"), max_tokens=1000).reason == "no_match"


def test_digits_versions_and_stop_words():
    from aegisflow.knowledge.search import _terms

    assert _terms("alpha") == ["alpha"]
    assert {"v1", "base64", "3", "12", "n", "1"} <= set(_terms("v1 base64 3.12 n+1"))
    assert search((entry(version_range=("2", "3")),), query(), max_tokens=1000).hits
    assert search((entry(),), query(text="và là của"), max_tokens=1000).reason == "no_match"


def test_project_scope():
    assert not search((entry(project_id="other"),), query(), max_tokens=1000).hits


def test_stack_scope():
    assert search((entry(stacks=("java",)),), query(), max_tokens=1000).dropped == {"stack": 1}


def test_version_scope():
    assert search((entry(version_range=("1", "2")),), query(), max_tokens=1000).dropped == {"version": 1}


def test_unknown_version_scope():
    result = search((entry(version_range=("1", "3")),), query(stack_version=None), max_tokens=1000)
    assert result.dropped == {"version_unknown": 1}


def test_revoked_scope():
    assert search((entry(state="revoked"),), query(), max_tokens=1000).dropped == {"revoked": 1}


def test_vietnamese_marks_same_score():
    accented = search((entry(),), query(text="quyền người dùng"), max_tokens=1000)
    plain = search((entry(),), query(text="quyen nguoi dung"), max_tokens=1000)
    assert accented == plain


def test_relevance_at_small_and_large_scales():
    target = entry(title="Trình duyệt kiểm thử", body="Bản ghi trạng thái", tags=())
    for entries in (
        (target,),
        (target, *(entry(id=f"noise-{i}", title=f"alpha{i}", body="omega", tags=()) for i in range(299))),
    ):
        assert search(entries, query(text="Trình duyệt kiểm thử"), max_tokens=1000).hits[0].id == "one"
        result = search(entries, query(text="trình thiên văn vũ trụ"), max_tokens=1000)
        assert not result.hits
        assert result.dropped.get("weak", 0) >= 1
        assert result.reason == "no_match"


def test_function_words_and_adjacent_syllables():
    assert not search((entry(),), query(text="the and with từ những của và"), max_tokens=1000).hits
    adjacent = entry(id="adjacent", title="bản ghi", body="", tags=())
    separated = entry(id="separated", title="bản mới ghi", body="", tags=())
    result = search((separated, adjacent), query(text="bản ghi"), max_tokens=1000)
    assert result.hits[0].id == "adjacent"
    assert result.hits[0].score > result.hits[1].score


def test_one_shared_syllable_is_not_enough():
    target = entry(title="Trình duyệt kiểm thử", body="Bản ghi trạng thái", tags=("retry",))
    for text in ("trình bày bản nhạc", "bản đồ thế giới"):
        result = search((target,), query(text=text), max_tokens=1000)
        assert not result.hits
        assert result.dropped == {"weak": 1}
    for text in ("lưu bản ghi mới", "nên retry mấy lần", "duyệt"):
        assert search((target,), query(text=text), max_tokens=1000).hits


def test_code_identifiers():
    target = entry(title="getByRole NOT NULL ETag", body="", tags=())
    for text in ("getByRole", "NOT NULL", "ETag"):
        assert search((target,), query(text=text), max_tokens=1000).hits


def test_retrieval_corpus_floor():
    from pathlib import Path

    from aegisflow.knowledge.retrieval import evaluate_retrieval, load_corpus

    entries, cases = load_corpus(Path(__file__).resolve().parents[3] / "evals/retrieval/1")
    report = evaluate_retrieval(entries, cases, search, 3000)
    assert report.hits >= 5
    assert report.wrong_answers <= 1
    assert report.leaks == 0
