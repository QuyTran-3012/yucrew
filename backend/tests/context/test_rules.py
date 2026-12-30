import pytest

from aegisflow.context.sources import SourceBundle, SourceItem


def item(path: str, text: str, required: bool = True) -> SourceItem:
    return SourceItem(
        path=path,
        start=1,
        end=len(text.splitlines()),
        sha256="a" * 64,
        reason="instruction",
        required=required,
        text=text,
    )


def test_required_rule_conflicts_report_only_locations():
    from aegisflow.context.rules import find_conflicts

    bundle = SourceBundle(
        sha="a" * 40,
        items=(
            item("a.md", "```aegisflow\nmode: first\n```"),
            item("b.md", "```aegisflow\nmode: second\n```"),
        ),
        skipped=(),
    )
    conflicts = find_conflicts(bundle)
    assert len(conflicts) == 1
    assert conflicts[0].key == "mode"
    assert {(s.path, s.line) for s in conflicts[0].sources} == {("a.md", 2), ("b.md", 2)}
    assert "first" not in repr(conflicts) and "second" not in repr(conflicts)


def test_invalid_rule_does_not_expose_content():
    from aegisflow.context.rules import RuleInvalid, find_conflicts

    bundle = SourceBundle(sha="a" * 40, items=(item("a.md", "```aegisflow\ninvalid text\n```"),), skipped=())
    with pytest.raises(RuleInvalid) as caught:
        find_conflicts(bundle)
    assert caught.value.code == "rule_invalid"
    assert caught.value.path == "a.md" and caught.value.line == 2
    assert "invalid text" not in str(caught.value)


def test_optional_conflict_is_excluded_and_single_source_is_not_conflict():
    from aegisflow.context.rules import excluded_optional, find_conflicts

    bundle = SourceBundle(
        sha="a" * 40,
        items=(
            item("a.md", "```aegisflow\nmode: one\nmode: two\n```"),
            item("b.md", "```aegisflow\nmode: three\n```", False),
        ),
        skipped=(),
    )
    conflicts = find_conflicts(bundle)
    assert len(conflicts) == 1
    assert {(source.path, source.line) for source in conflicts[0].sources} == {("a.md", 2), ("a.md", 3)}
    assert excluded_optional(bundle) == ("b.md",)


def test_same_required_value_twice_is_not_a_conflict():
    from aegisflow.context.rules import find_conflicts

    bundle = SourceBundle(
        sha="a" * 40,
        items=(item("a.md", "```aegisflow\nmode: same\nmode: same\n```"),),
        skipped=(),
    )
    assert find_conflicts(bundle) == ()


def test_rule_parser_handles_windows_fences_and_unclosed_fence():
    from aegisflow.context.rules import find_conflicts

    bundle = SourceBundle(
        sha="a" * 40,
        items=(
            item("a.md", "```aegisflow\r\nmode: one\r\n```\r\n"),
            item("b.md", "```aegisflow\nmode: two\n```"),
            item("c.md", "````\n```aegisflow\nmode: ignored\n```\n````"),
            item("d.md", "```aegisflow\nmode: unclosed\n"),
        ),
        skipped=(),
    )
    conflicts = find_conflicts(bundle)
    assert {(source.path, source.line) for source in conflicts[0].sources} == {("a.md", 2), ("b.md", 2)}
