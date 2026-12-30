import time

import pytest

from aegisflow.context.globs import overlaps


@pytest.mark.parametrize(
    ("left", "right", "expected"),
    (
        ("**/*.ts", "src/lib/*.tsx", False),
        ("src/**", "**/*.tsx", True),
        ("a/**/b", "a/b", True),
        ("[ab].ts", "b.ts", True),
        ("?.ts", "é.ts", True),
        ("src/a.ts", "src/b.ts", False),
        ("**/a", "a/**", True),
        ("a/**/b", "a/c/b", True),
    ),
)
def test_glob_overlap_table_is_symmetric(left, right, expected):
    assert overlaps(left, right) is expected
    assert overlaps(right, left) is expected


def test_many_recursive_globs_are_bounded():
    left = "/".join(["**", "a"] * 12)
    right = "/".join(["**", "b"] * 12)
    start = time.monotonic()
    assert overlaps(left, right) is False
    assert overlaps(right, left) is False
    assert time.monotonic() - start < 2


def test_names_with_brackets_and_spaces_are_literal_names_too():
    from aegisflow.context.globs import matches

    for path in ("app/[id]/page.tsx", "app/[...slug]/a b.tsx", "app/(shop)/x.tsx"):
        assert matches(path, path)
        assert overlaps(path, path)
        assert overlaps(path, "**/*.tsx") and overlaps("app/**", path)
    assert matches("app/[id]/page.tsx", "app/[id]/*.tsx")
    assert not matches("app/[id]/page.tsx", "app/[slug]/page.tsx")
    assert overlaps("a b*.ts", "*b.ts")
