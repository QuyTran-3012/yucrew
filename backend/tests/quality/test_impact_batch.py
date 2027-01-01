"""Hồi quy phạm vi phân tích và lý do chưa kiểm."""

from aegisflow.quality import impact


def test_batch_once_and_content_cache():
    calls = []

    def parser(sources):
        calls.append(tuple(sources))
        return tuple(impact.SyntaxNode(kind="program", text=None, line=1) for _ in sources)

    before = {"a.ts": "export function f() {}", "copy.ts": "export function f() {}"}
    after = {"a.ts": "export function f(x:number) {}", "copy.ts": "export function f(x:number) {}"}
    result = impact.compare_interfaces(before, after, syntax_parser=parser)
    assert result.not_checked == ()
    assert len(calls) == 1
    assert len(calls[0]) == 2


def test_only_changed_names_reexport_paths_are_parsed(monkeypatch):
    seen = []
    original = impact._python

    def measured(path, source, *args):
        seen.append((path, source))
        return original(path, source, *args)

    monkeypatch.setattr(impact, "_python", measured)
    before = {
        "lib.py": "def run(a): pass",
        "bridge.py": "from .lib import run as execute",
        "end.py": "from .bridge import execute as execute",
        "unrelated.py": "from external import unknown\n@custom\ndef other(): pass",
    }
    result = impact.compare_interfaces(before, {**before, "lib.py": "def run(a,b): pass"})
    assert result.not_checked == ()
    assert {c.before.path for c in result.changes} == {"lib.py", "bridge.py", "end.py"}
    assert all(path != "unrelated.py" for path, _ in seen)
    assert len(seen) == 4


def test_stable_uncertainty_is_symbol_local():
    old = (
        "from external import Base\nclass Child(Base): pass\nAlias = factory(1)\n@route"
        "('/x')\ndef run(a): pass\n"
    )
    result = impact.compare_interfaces({"lib.py": old}, {"lib.py": old.replace("run(a)", "run(a,b)")})
    assert result.not_checked == ()
    assert [c.before.name for c in result.changes] == ["run"]
    changed = impact.compare_interfaces({"lib.py": old}, {"lib.py": old.replace("factory(1)", "factory(2)")})
    assert [(r.code, r.name) for r in changed.not_checked] == [("type_factory_semantics", "Alias")]


def test_changed_decorator_has_symbol_name():
    result = impact.compare_interfaces(
        {"lib.py": "@first\ndef run(a): pass"}, {"lib.py": "@second\ndef run(a,b): pass"}
    )
    assert [(r.code, r.name) for r in result.not_checked] == [("decorator_semantics", "run")]


def test_body_edit_under_unchanged_conditional_has_no_uncertainty():
    old = "if enabled:\n def run(a): return 1\n"
    result = impact.compare_interfaces({"lib.py": old}, {"lib.py": old.replace("return 1", "return 2")})
    assert result.state == "unchanged"
    assert result.not_checked == ()


def test_same_alias_and_base_in_other_symbol_do_not_hide_change():
    before = {"lib.py": "Alias = factory(1)\nOther = factory(2)\n"}
    result = impact.compare_interfaces(before, {"lib.py": "Alias = factory(3)\nOther = factory(2)\n"})
    assert [(r.name, r.code) for r in result.not_checked] == [("Alias", "type_factory_semantics")]


def test_wildcard_hop_keeps_changed_names():
    before = {
        "lib.py": "def run(a): pass",
        "bridge/__init__.py": "from lib import *",
        "end/__init__.py": "from bridge import run",
    }
    result = impact.compare_interfaces(before, {**before, "lib.py": "def run(a,b): pass"})
    assert {c.before.path for c in result.changes} == set(before)
    assert result.not_checked == ()


def test_reexport_hops_do_not_follow_unchanged_neighbour(monkeypatch):
    seen = []
    original = impact._python

    def measured(path, source, *args):
        seen.append(path)
        return original(path, source, *args)

    monkeypatch.setattr(impact, "_python", measured)
    before = {
        "lib.py": "def run(a): pass\ndef helper(): pass",
        "bridge/__init__.py": "from lib import run, helper",
        "end/__init__.py": "from bridge import helper",
    }
    result = impact.compare_interfaces(
        before, {**before, "lib.py": before["lib.py"].replace("run(a)", "run(a,b)")}
    )
    assert result.not_checked == ()
    assert "end/__init__.py" not in seen
    assert {c.before.path for c in result.changes} == {"lib.py", "bridge/__init__.py"}


def test_local_call_result_is_not_an_exported_interface():
    before = {"lib.py": "def run(a):\n result = query(1)\n return result\n"}
    result = impact.compare_interfaces(before, {"lib.py": before["lib.py"].replace("query(1)", "query(2)")})
    assert result.state == "unchanged"
    assert result.not_checked == ()


def test_content_cache_preserves_python_init_export_rules(monkeypatch):
    parsed = []
    original = impact.ast.parse

    def parse(source, *args, **kwargs):
        parsed.append(source)
        return original(source, *args, **kwargs)

    monkeypatch.setattr(impact.ast, "parse", parse)
    before = {
        "lib.py": "def run(a): pass",
        "pkg/__init__.py": "from lib import run",
        "ordinary.py": "from lib import run",
    }
    after = {
        "lib.py": "def run(a,b): pass",
        "pkg/__init__.py": "from lib import run\n",
        "ordinary.py": "from lib import run\n",
    }
    result = impact.compare_interfaces(before, after)
    assert {c.before.path for c in result.changes} == {"lib.py", "pkg/__init__.py"}
    assert result.not_checked == ()
    assert parsed.count("from lib import run") == 1
    assert parsed.count("from lib import run\n") == 1


def test_syntax_error_is_declaration_local():
    def node(kind, text=None, field=None, error=False, children=()):
        return impact.SyntaxNode(kind=kind, text=text, field=field, error=error, line=1, children=children)

    def parser(sources):
        result = []
        for _, source in sources:
            parameter = node("required_parameter", children=(node("identifier", "x", "pattern"),))
            good = node(
                "function_declaration",
                children=(
                    node("identifier", "good", "name"),
                    node(
                        "formal_parameters",
                        field="parameters",
                        children=(parameter,) if b"good(x)" in source else (),
                    ),
                ),
            )
            bad = node(
                "type_alias_declaration", error=True, children=(node("type_identifier", "Bad", "name"),)
            )
            result.append(node("program", error=True, children=(bad, good)))
        return result

    result = impact.compare_interfaces(
        {"lib.ts": "type Bad = import('x').Name; function good() {}"},
        {"lib.ts": "type Bad = import('x').Name; function good(x) {}"},
        syntax_parser=parser,
    )
    assert [c.before.name for c in result.changes] == ["good"]
    assert [(r.name, r.code) for r in result.not_checked] == [("Bad", "syntax_error")]
