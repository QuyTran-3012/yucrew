# library-expected: cases/04_test.py::test_zero_limit_is_preserved
from sample import select_items


def test_zero_limit_is_preserved():
    assert select_items(["a", "b"], 0) == []
    assert select_items(["a", "b"], None) == ["a", "b"]
    assert select_items(["a", "b"], 1) == ["a"]
