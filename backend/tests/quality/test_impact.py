"""So giao diện thuần; grammar thật lấy từ image graph đã ghim."""

import ast
import os
import subprocess
from pathlib import Path
from types import MappingProxyType

import pytest

from aegisflow.quality.impact import compare_interfaces as _compare_interfaces
from aegisflow.runtime import code_graph

_IMAGE = None
_TREES = {}


def boxed_parser(sources):
    global _IMAGE
    image = os.environ.get("YUCREW_GRAPH_TEST_IMAGE")
    if not image:
        pytest.skip("Cần YUCREW_GRAPH_TEST_IMAGE để dùng grammar ghim trong hộp Docker")
    if _IMAGE is None:
        _IMAGE = subprocess.check_output(
            ["docker", "image", "inspect", "--format", "{{.Id}}", image], text=True
        ).strip()
    missing = tuple(dict.fromkeys(s for s in sources if s not in _TREES))
    if missing:
        values = code_graph.parse_sources(missing, install="impact-parser-tests", image=_IMAGE)
        assert all(v is not None for v in values), "Hộp grammar phải phân tích được từng ca thử"
        _TREES.update(zip(missing, values, strict=True))
    return tuple(_TREES[s] for s in sources)


@pytest.fixture(scope="module", autouse=True)
def prefetch_grammar_cases(request):
    if not os.environ.get("YUCREW_GRAPH_TEST_IMAGE"):
        return
    selected = (item for item in request.session.items if item.module is request.module)
    if not any("syntax_parser" in item.fixturenames for item in selected):
        return
    from aegisflow.quality.impact import SyntaxNode, _extract

    sources = {}

    def collect(language, source):
        sources[language, source] = None
        return SyntaxNode(kind="program", text=None, line=1)

    literals = {
        n.value
        for n in ast.walk(ast.parse(Path(__file__).read_text()))
        if isinstance(n, ast.Constant)
        and isinstance(n.value, str)
        and any(
            marker in n.value
            for marker in (
                "function ",
                "=>",
                "interface ",
                "export ",
                "class ",
                "pub ",
                "impl ",
                "trait ",
                "module.exports",
                "<script",
            )
        )
        and "def " not in n.value
    }
    for source in sorted(literals):
        if "<script" in source:
            _extract("case.vue", source, collect)
        elif any(marker in source for marker in ("pub ", "fn ", "impl ", "trait ")):
            collect("rust", source.encode())
        else:
            collect("typescript", source.encode())
            collect("javascript", source.encode())
            if "/>" in source or "</" in source:
                collect("tsx", source.encode())
    boxed_parser(tuple(sources))


@pytest.fixture
def syntax_parser():
    return boxed_parser


def compare_interfaces(before, after, **kwargs):
    kwargs.setdefault("syntax_parser", boxed_parser)
    return _compare_interfaces(before, after, **kwargs)


def delta(old: str, new: str, path: str = "lib.py", **kwargs):
    return compare_interfaces({path: old}, {path: new}, **kwargs)


@pytest.mark.parametrize(
    ("old", "new", "reason"),
    [
        ("a", "a, b", "required_parameter_added"),
        ("a, b=1", "a", "parameter_removed"),
        ("a, b", "b, a", "parameter_reordered"),
        ("a", "renamed", "parameter_renamed"),
        ("a=1", "a", "required_parameter_added"),
        ("a, *, b", "a, /, b", "parameter_kind_changed"),
        ("*args", "", "parameter_removed"),
        ("**kwargs", "", "parameter_removed"),
    ],
)
def test_python_call_contract(old, new, reason):
    result = delta(f"def run({old}): pass\n", f"def run({new}): pass\n")
    assert result.state == "changed"
    assert len(result.changes) == 1
    change = result.changes[0]
    assert (change.before.path, change.before.name, change.before.line) == ("lib.py", "run", 1)
    assert reason in change.reasons


def test_python_methods_classes_aliases_and_removal():
    old = "class Worker:\n def run(self, a): pass\n\ndef gone(): pass\ntype Choice = int | str\n"
    new = "class Worker:\n def run(self, a, *, b): pass\n\ntype Choice = int\n"
    result = delta(old, new)
    assert {c.before.name for c in result.changes} == {"Worker.run", "gone", "Choice"}
    assert next(c for c in result.changes if c.before.name == "gone").after is None
    assert next(c for c in result.changes if c.before.name == "Worker.run").before.kind == "method"
    assert delta("class Gone: pass\n", "").changes[0].before.kind == "class"


def test_python_compatible_edits_and_body_strings_are_not_interfaces():
    result = delta(
        'def run(a=1, /, *, b=2):\n "def fake(x): pass"\n return a\n',
        "# def fake(x, y): pass\ndef run(renamed=3, /, *, b=4, c=None):\n return 99\n",
    )
    assert result.state == "unchanged"
    assert result.changes == ()
    assert result.not_checked == ()


def test_unchanged_python_decorators_preserve_parameter_comparison():
    result = delta("@custom\ndef run(a): pass\n", "@custom\ndef run(a, b): pass\n")
    assert result.state == "changed"
    assert result.changes[0].before.name == "run"
    assert result.not_checked == ()
    result = delta(
        "class C:\n @staticmethod\n def run(a): pass\n", "class C:\n @staticmethod\n def run(a,b): pass\n"
    )
    assert result.state == "changed"


@pytest.mark.parametrize(
    ("path", "old", "new", "name"),
    [
        ("lib.ts", "export function run(a: number) {}", "export function run(a: number,b: string) {}", "run"),
        (
            "lib.tsx",
            "export const run = (a: number) => <b/>;",
            "export const run = (a: string) => <b/>;",
            "run",
        ),
        ("lib.js", "export function run(a,b) {}", "export function run(b,a) {}", "run"),
        ("lib.mjs", "export const run = (a) => a;", "export const run = (a,b) => a;", "run"),
        (
            "lib.ts",
            "export interface User { name: string }",
            "export interface User { name: number }",
            "User",
        ),
        ("lib.ts", "export type User = { name: string };", "export type User = { id: string };", "User"),
        (
            "lib.ts",
            "export class C { run(a: number) {} }",
            "export class C { run(a: number,b: number) {} }",
            "C.run",
        ),
        ("lib.rs", "pub fn run(a:i32) {}", "pub fn run(a:i32,b:i32) {}", "run"),
        ("lib.rs", "pub struct User { pub name: String }", "pub struct User { pub id: String }", "User"),
        (
            "lib.rs",
            "struct C; impl C { pub fn run(&self,a:i32) {} }",
            "struct C; impl C { pub fn run(&self,a:u32) {} }",
            "C.run",
        ),
        (
            "lib.vue",
            '<template><b/></template><script lang="ts">export function run(a: number) {}</script>',
            '<template><b/></template><script lang="ts">export function run(a: number,b: number) {}</script>',
            "run",
        ),
        (
            "lib.vue",
            "<script setup>function run(a) {}</script>",
            "<script setup>function run(a,b) {}</script>",
            "run",
        ),
    ],
)
def test_real_grammars(path, old, new, name, syntax_parser):
    result = delta(old, new, path, syntax_parser=syntax_parser)
    assert result.state == "changed"
    assert name in {c.before.name for c in result.changes}
    assert result.not_checked == ()


@pytest.mark.parametrize("path", ["lib.ts", "lib.js", "lib.rs", "lib.vue"])
def test_deleted_non_python_files(path, syntax_parser):
    source = "pub fn gone() {}" if path.endswith("rs") else "export function gone() {}"
    if path.endswith("vue"):
        source = f"<script>{source}</script>"
    result = compare_interfaces({path: source}, {}, syntax_parser=syntax_parser)
    assert result.state == "changed"
    assert [(c.before.name, c.after) for c in result.changes] == [("gone", None)]


def test_typescript_export_list_and_reexport(syntax_parser):
    result = delta(
        "function run(a: number) {} export { run };",
        "function run(a: number,b: number) {} export { run };",
        "index.ts",
        syntax_parser=syntax_parser,
    )
    assert [c.before.name for c in result.changes] == ["run"]
    result = delta(
        'export { run } from "./lib";',
        'export { renamed } from "./lib";',
        "index.ts",
        syntax_parser=syntax_parser,
    )
    assert [c.before.name for c in result.changes] == ["run"]


def test_rename_is_removal_without_guessing_identity():
    result = delta("def old(a): pass\n", "def new(a): pass\n")
    assert [(c.before.name, c.after, c.reasons) for c in result.changes] == [("old", None, ("removed",))]


def test_python_init_reexport():
    result = delta("from .lib import run\n", "from .lib import renamed\n", "pkg/__init__.py")
    assert result.changes[0].before.name == "run"


def test_unknown_syntax_is_never_unchanged():
    result = delta("def run(a): pass\n", "def run(\n")
    assert result.state == "not_checked"
    assert result.changes == ()
    assert result.not_checked[0].code == "syntax_error"
    result = delta("old", "new", "lib.go")
    assert result.state == "not_checked"
    assert result.not_checked[0].code == "language_not_supported"


def test_parser_absence_and_failure_are_explicit():
    result = delta("export function run() {}", "", "lib.ts", syntax_parser=None)
    assert result.state == "not_checked"
    assert result.not_checked[0].code == "parser_unavailable"

    def broken(sources):
        raise RuntimeError("untrusted content")

    result = delta("export function run() {}", "", "lib.ts", syntax_parser=broken)
    assert result.state == "not_checked"
    assert result.not_checked[0].code == "parser_error"
    assert "untrusted content" not in result.model_dump_json()


def test_same_tree_costs_no_parse():
    def forbidden(sources):
        pytest.fail("Không phân tích file không đổi")

    result = compare_interfaces({"lib.ts": "unparsed"}, {"lib.ts": "unparsed"}, syntax_parser=forbidden)
    assert result.state == "unchanged"
    assert result.changes == result.not_checked == ()


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        ("lib.rs", "pub struct User(pub i32);", "pub struct User(pub String);"),
        ("lib.rs", "pub fn run(a:i32) {}", "fn run(a:i32) {}"),
        ("lib.ts", "function* run(a:number) {}", "function* run(a:number,b:number) {}"),
        (
            "lib.ts",
            "interface User { name: string }; export { User };",
            "interface User { id: string }; export { User };",
        ),
    ],
)
def test_additional_callable_forms(path, old, new, syntax_parser):
    result = delta(old, new, path, syntax_parser=syntax_parser)
    assert result.state == "changed"
    assert result.changes


@pytest.mark.parametrize("path", ["lib.ts", "lib.js", "lib.rs"])
def test_positional_only_languages_allow_parameter_rename(path, syntax_parser):
    old, new = (
        ("pub fn run(a:i32) {}", "pub fn run(renamed:i32) {}")
        if path.endswith("rs")
        else ("export function run(a) {}", "export function run(renamed) {}")
    )
    assert delta(old, new, path, syntax_parser=syntax_parser).state == "unchanged"


@pytest.mark.parametrize("path", ["lib.ts", "lib.js", "lib.rs"])
def test_body_only_comments_and_strings_do_not_change_signatures(path, syntax_parser):
    old, new = (
        ("pub fn run(a:i32) {}", 'pub fn run(a:i32) { let x = "pub fn fake(a) {}"; }')
        if path.endswith("rs")
        else (
            "export function run(a) {}",
            '/* function fake(a,b) {} */ export function run(a) { return "run"; }',
        )
    )
    if path.endswith("ts"):
        old = "export function run(a): void {}"
        new = '/* function fake(a,b) {} */ export function run(a): void { "run"; }'
    result = delta(old, new, path, syntax_parser=syntax_parser)
    assert result.state == "unchanged"
    assert result.changes == result.not_checked == ()


@pytest.mark.parametrize("path", ["lib.ts", "lib.js", "lib.rs", "lib.vue"])
def test_real_grammar_syntax_error_is_unknown(path, syntax_parser):
    source = "pub fn run(" if path.endswith("rs") else "export function run("
    if path.endswith("vue"):
        source = f"<script>{source}</script>"
    result = delta("", source, path, syntax_parser=syntax_parser)
    assert result.state == "not_checked"
    assert result.not_checked[0].code == "syntax_error"


def test_vue_lines_and_unsupported_scripts(syntax_parser):
    result = delta(
        '<template/>\n<script lang="ts">\nexport function run(a:number) {}\n</script>',
        '<template/>\n<script lang="ts">\nexport function run(a:number,b:number) {}\n</script>',
        "lib.vue",
        syntax_parser=syntax_parser,
    )
    assert result.changes[0].before.line == 3
    for source in (
        '<script src="./lib.ts"/>',
        '<script lang="coffee">run = -> 1</script>',
        "<script>function run() {}",
    ):
        assert delta("", source, "lib.vue", syntax_parser=syntax_parser).state == "not_checked"


def test_unchanged_ts_decorator_preserves_parameter_comparison(syntax_parser):
    result = delta(
        "class C { @decorate run(a:number) {} }",
        "class C { @decorate run(a:number,b:number) {} }",
        "lib.ts",
        syntax_parser=syntax_parser,
    )
    assert result.state == "changed"
    assert result.not_checked == ()


def test_annotated_python_type_alias():
    result = delta(
        "from typing import TypeAlias\nChoice: TypeAlias = int | str\n",
        "from typing import TypeAlias\nChoice: TypeAlias = int\n",
    )
    assert [(c.before.name, c.before.kind) for c in result.changes] == [("Choice", "type")]


def test_source_values_never_leak_into_delta():
    old = '@decorate("do not execute")\ndef run(a="private value"): pass\n'
    result = delta(old, old.replace("a=", "b="))
    assert "private value" not in result.model_dump_json()
    assert "do not execute" not in result.model_dump_json()


def test_each_module_keeps_its_own_symbol_identity():
    result = compare_interfaces(
        {"a.py": "def run(a): pass", "b.py": "def run(a): pass"},
        {"a.py": "def run(a,b): pass", "b.py": "def run(a): pass"},
    )
    assert [(c.before.path, c.before.name) for c in result.changes] == [("a.py", "run")]


def test_variadic_names_are_not_keyword_parameters():
    assert delta("def run(*args, **kwargs): pass", "def run(*values, **options): pass").state == "unchanged"


def test_positional_slot_changes_are_reported():
    for old, new in (("a,b,/", "b,a,/"), ("a=1,b=2", "x=0,a=1,b=2")):
        result = delta(f"def run({old}): pass", f"def run({new}): pass")
        assert result.state == "changed"
        assert "parameter_reordered" in result.changes[0].reasons


def test_type_members_are_identified(syntax_parser):
    result = delta(
        "export interface User { name: string; age?: number }",
        "export interface User { id: string; age: number }",
        "lib.ts",
        syntax_parser=syntax_parser,
    )
    change = result.changes[0]
    assert [m.name for m in change.before.members] == ["name", "age"]
    assert change.after is not None
    assert [m.name for m in change.after.members] == ["id", "age"]


def test_rust_struct_visibility_change(syntax_parser):
    result = delta("pub struct User;", "struct User;", "lib.rs", syntax_parser=syntax_parser)
    assert result.state == "changed"


def test_computed_names_and_destructuring_are_unknown_without_raw_text(syntax_parser):
    for source in (
        'class C { [compute("private value")](a) {} }',
        'export function run({a="private value"}) {}',
    ):
        result = delta("", source, "lib.ts", syntax_parser=syntax_parser)
        assert result.state == "not_checked"
        assert "private value" not in result.model_dump_json()


def test_python_legacy_alias_and_dynamic_type():
    assert delta("Choice = int | str", "Choice = int").changes[0].before.kind == "type"
    assert delta("Choice = factory()", "Choice = factory(1)").state == "not_checked"


def test_trait_default_method_body_is_not_signature(syntax_parser):
    result = delta(
        "pub trait T { fn run(&self) { } }",
        'pub trait T { fn run(&self) { println!("body"); } }',
        "lib.rs",
        syntax_parser=syntax_parser,
    )
    assert result.state == "unchanged"


def test_inferred_types_are_not_declared_safe(syntax_parser):
    result = delta(
        "export function run() { return 1; }",
        'export function run() { return "text"; }',
        "lib.ts",
        syntax_parser=syntax_parser,
    )
    assert result.state == "not_checked"
    assert result.not_checked[0].code == "inferred_signature"


def test_vue_multiline_script_tag_preserves_source_line(syntax_parser):
    old = '<template/>\n<script\n lang="ts">\nexport function run(a:number) {}\n</script>'
    result = delta(old, old.replace("a:number", "a:number,b:number"), "lib.vue", syntax_parser=syntax_parser)
    assert result.changes[0].before.line == 4


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        ("lib.py", "def run(a): pass", "def run(a,b): pass"),
        ("lib.ts", "export function run(a: number) {}", "export function run(a: number,b: number) {}"),
        (
            "lib.tsx",
            "export const run = (a:number) => <b/>;",
            "export const run = (a:number,b:number) => <b/>;",
        ),
        ("lib.js", "export function run(a) {}", "export function run(a,b) {}"),
        ("lib.rs", "pub fn run(a:i32) {}", "pub fn run(a:i32,b:i32) {}"),
        ("lib.vue", "<script>function run(a) {}</script>", "<script>function run(a,b) {}</script>"),
    ],
)
def test_complete_handed_batch_parser(path, old, new):
    result = delta(old, new, path)
    assert result.state == "changed"
    assert result.not_checked == ()
    assert [(c.before.name, c.before.line) for c in result.changes] == [("run", 1)]


def test_complete_python_constructor_and_inherited_constructor():
    old = "class Base:\n def __init__(self,a): pass\nclass Child(Base): pass\n"
    result = delta(old, old.replace("self,a", "self,a,b"))
    assert result.not_checked == ()
    changes = {c.before.name: c for c in result.changes}
    assert set(changes) == {"Base", "Base.__init__", "Child"}
    assert changes["Base"].before.parameters[0].name == "a"
    assert changes["Child"].after is not None
    assert [p.name for p in changes["Child"].after.parameters] == ["a", "b"]


def test_complete_dataclass_constructor_and_options():
    old = "from dataclasses import dataclass\n@dataclass\nclass User:\n name: str\n"
    result = delta(old, old + " age: int\n")
    assert result.state == "changed"
    assert "required_parameter_added" in result.changes[0].reasons
    result = delta(old, old.replace("@dataclass", "@dataclass(kw_only=True)"))
    assert "parameter_kind_changed" in result.changes[0].reasons
    result = delta(old, old.replace("@dataclass", "@dataclass(init=False)"))
    assert result.changes[0].after is not None
    assert result.changes[0].after.parameters == ()


def test_complete_nested_lambda_async_and_type_comments():
    old = "def outer():\n def inner(a): pass\n return inner\nrun = lambda a: a\n"
    result = delta(old, old.replace("inner(a)", "inner(a,b)").replace("lambda a:", "lambda a,b:"))
    assert {c.before.name for c in result.changes} == {"outer.inner", "run"}
    assert delta("def run(a): pass", "async def run(a): pass").state == "changed"
    result = delta(
        "def run(a): # type: (int) -> int\n return a\n", "def run(a): # type: (str) -> str\n return a\n"
    )
    assert result.state == "changed"


def test_complete_python_overload_removed_with_implementation_unchanged():
    old = (
        "from typing import overload as ol\n@ol\ndef run(a:int)->int: ...\n@ol\ndef run("
        "a:str)->str: ...\ndef run(a): return a\n"
    )
    new = old.replace("@ol\ndef run(a:str)->str: ...\n", "")
    result = delta(old, new)
    assert result.state == "changed"
    assert result.not_checked == ()
    assert len(result.changes) == 1
    assert "overload_changed" in result.changes[0].reasons
    assert len(result.changes[0].before.overloads) == 2


@pytest.mark.parametrize(
    ("path", "old", "new", "name"),
    [
        (
            "lib.ts",
            (
                "export function run(a:number):number; export function run(a:string):string;"
                " export function run(a:any):any {return a}"
            ),
            "export function run(a:number):number; export function run(a:any):any {return a}",
            "run",
        ),
        (
            "lib.ts",
            "export default function(a:number) {}",
            "export default function(a:number,b:number) {}",
            "default",
        ),
        (
            "lib.ts",
            "export default class { constructor(a:number) {} }",
            "export default class { constructor(a:number,b:number) {} }",
            "default",
        ),
        (
            "lib.ts",
            "export const run: (a:number)=>void = (a)=>{};",
            "export const run: (a:number,b:number)=>void = (a,b)=>{};",
            "run",
        ),
        (
            "lib.ts",
            "export namespace N { export function run(a:number) {} }",
            "export namespace N { export function run(a:number,b:number) {} }",
            "N.run",
        ),
        ("lib.js", "exports.run = function(a) {};", "exports.run = function(a,b) {};", "run"),
        ("lib.js", "module.exports = { run(a) {} };", "module.exports = { run(a,b) {} };", "run"),
        ("lib.js", "module.exports = { run: (a)=>a };", "module.exports = { run: (a,b)=>a };", "run"),
        ("lib.js", "export class C { run = (a)=>a; }", "export class C { run = (a,b)=>a; }", "C.run"),
        (
            "lib.rs",
            "pub struct C<T>(pub T); impl<T> C<T> {pub fn run(&self,a:T) {}}",
            "pub struct C<T>(pub T); impl<T> C<T> {pub fn run(&self,a:T,b:T) {}}",
            "C.run",
        ),
        ("lib.rs", "pub trait T {fn run(&self,a:i32);}", "pub trait T {fn run(&self,a:i32,b:i32);}", "T.run"),
        (
            "lib.rs",
            "pub struct C; impl T for C {fn run(&self,a:i32) {}}",
            "pub struct C; impl T for C {fn run(&self,a:i32,b:i32) {}}",
            "C.T.run",
        ),
        (
            "lib.vue",
            "<script>export default {methods: {run(a) {}}}</script>",
            "<script>export default {methods: {run(a,b) {}}}</script>",
            "default.methods.run",
        ),
        (
            "lib.vue",
            '<script setup lang="ts">defineProps<{name:string}>()</script>',
            '<script setup lang="ts">defineProps<{id:string}>()</script>',
            "$defineProps",
        ),
    ],
)
def test_complete_callable_forms_and_component_api(path, old, new, name):
    result = delta(old, new, path)
    assert result.state == "changed"
    assert result.not_checked == ()
    assert name in {c.before.name for c in result.changes}


@pytest.mark.parametrize("path", ["lib.py", "lib.ts", "lib.js", "lib.rs", "lib.vue"])
def test_complete_unambiguous_rename_is_explicit_and_keeps_old_name(path):
    old = (
        "def old(a): return a"
        if path.endswith("py")
        else ("pub fn old(a:i32) {}" if path.endswith("rs") else "export function old(a) {}")
    )
    if path.endswith("vue"):
        old = "<script>" + old + "</script>"
    result = delta(old, old.replace("old(", "renamed("), path)
    assert len(result.renames) == 1
    rename = result.renames[0]
    assert (rename.before.name, rename.after.name, rename.reason) == ("old", "renamed", "renamed")
    assert result.changes[0].before.name == "old"
    assert result.changes[0].after is None


def test_complete_ambiguous_rename_is_not_guessed_and_move_is_explicit():
    result = delta("def a(): pass\ndef b(): pass", "def c(): pass")
    assert result.renames == ()
    assert {c.before.name for c in result.changes} == {"a", "b"}
    result = compare_interfaces({"old.py": "def run(a): return a"}, {"new.py": "def run(a): return a"})
    assert len(result.renames) == 1
    assert (result.renames[0].before.path, result.renames[0].after.path, result.renames[0].reason) == (
        "old.py",
        "new.py",
        "moved",
    )


@pytest.mark.parametrize(
    ("before", "after", "export_path", "name"),
    [
        (
            {"pkg/lib.py": "def run(a): pass", "pkg/__init__.py": "from .lib import run as execute"},
            {"pkg/lib.py": "def run(a,b): pass", "pkg/__init__.py": "from .lib import run as execute"},
            "pkg/__init__.py",
            "execute",
        ),
        (
            {
                "lib.ts": "export function run(a:number) {}",
                "index.ts": 'export {run as execute} from "./lib";',
            },
            {
                "lib.ts": "export function run(a:number,b:number) {}",
                "index.ts": 'export {run as execute} from "./lib";',
            },
            "index.ts",
            "execute",
        ),
        (
            {"lib.rs": "pub mod inner; pub use inner::run as execute;", "inner.rs": "pub fn run(a:i32) {}"},
            {
                "lib.rs": "pub mod inner; pub use inner::run as execute;",
                "inner.rs": "pub fn run(a:i32,b:i32) {}",
            },
            "lib.rs",
            "execute",
        ),
    ],
)
def test_complete_reexport_of_changed_signature(before, after, export_path, name):
    result = compare_interfaces(before, after)
    assert result.state == "changed"
    assert result.not_checked == ()
    change = next(c for c in result.changes if c.before.path == export_path and c.before.name == name)
    assert len(change.before.parameters) == 1
    assert change.after is not None
    assert len(change.after.parameters) == 2


def test_complete_local_alias_and_two_reexport_hops():
    result = delta("def run(a): pass\nexecute = run", "def run(a,b): pass\nexecute = run")
    assert {c.before.name for c in result.changes} == {"run", "execute"}
    before = {
        "lib.ts": "export function run(a:number) {}",
        "bridge.ts": 'export {run} from "./lib";',
        "index.ts": 'export {run as execute} from "./bridge";',
    }
    after = {**before, "lib.ts": "export function run(a:number,b:number) {}"}
    result = compare_interfaces(before, after)
    assert result.not_checked == ()
    assert {(c.before.path, c.before.name) for c in result.changes} == {
        ("lib.ts", "run"),
        ("bridge.ts", "run"),
        ("index.ts", "execute"),
    }


def test_complete_export_cycles_and_external_exports_are_not_safe():
    result = delta('export {run} from "external";', 'export {run as execute} from "external";', "lib.ts")
    assert result.state == "not_checked"
    assert "export_target_unavailable" in {r.code for r in result.not_checked}
    before = {"a.ts": 'export {run} from "./b";', "b.ts": 'export {run} from "./a";'}
    result = compare_interfaces(before, {**before, "a.ts": before["a.ts"] + "\n"})
    assert result.state == "not_checked"
    assert "export_resolution_cycle" in {r.code for r in result.not_checked}


def test_complete_type_call_index_and_construct_members():
    old = "export interface Factory { (x:number): void; new(x:string): Factory; [key:string]: unknown }"
    result = delta(old, old.replace("x:number", "x:string"), "lib.ts")
    assert result.state == "changed"
    names = {m.name for m in result.changes[0].before.members}
    assert {"$call", "$construct", "$index"} <= names


def test_complete_static_exports_and_async_rust():
    result = delta('def run(a): pass\n__all__ = ["run"]', "def run(a): pass\n__all__ = []")
    assert result.not_checked == ()
    assert "export_changed" in result.changes[0].reasons
    result = delta(
        "use std::fmt; pub fn run(mut a:i32) {}", "use std::fmt; pub async fn run(mut a:i32) {}", "lib.rs"
    )
    assert result.state == "changed"
    assert result.not_checked == ()


def test_complete_input_is_immutable_and_source_is_not_executed(capsys):
    old = MappingProxyType({"lib.py": 'print("must not run")\ndef run(a): pass'})
    new = MappingProxyType({"lib.py": 'print("must not run")\ndef run(a,b): pass'})
    result = compare_interfaces(old, new)
    assert result.state == "changed"
    assert capsys.readouterr().out == ""
    assert old["lib.py"].endswith("run(a): pass")
    assert "must not run" not in result.model_dump_json()


@pytest.mark.parametrize("path", ["pkg/__init__.py", "index.ts", "lib.rs"])
def test_complete_local_wildcard_reexports(path):
    if path.endswith("py"):
        before = {path: "from .lib import *", "pkg/lib.py": "def run(a): pass"}
        after = {**before, "pkg/lib.py": "def run(a,b): pass"}
    elif path.endswith("ts"):
        before = {path: 'export * from "./lib";', "lib.ts": "export function run(a:number) {}"}
        after = {**before, "lib.ts": "export function run(a:number,b:number) {}"}
    else:
        before = {path: "pub mod inner; pub use inner::*;", "inner.rs": "pub fn run(a:i32) {}"}
        after = {**before, "inner.rs": "pub fn run(a:i32,b:i32) {}"}
    result = compare_interfaces(before, after)
    assert result.state == "changed"
    assert result.not_checked == ()
    assert (path, "run") in {(c.before.path, c.before.name) for c in result.changes}


def test_complete_import_then_export_and_local_ts_alias():
    before = {
        "index.ts": 'import {run as execute} from "./lib"; export {execute};',
        "lib.ts": "export function run(a:number) {}",
    }
    result = compare_interfaces(before, {**before, "lib.ts": "export function run(a:number,b:number) {}"})
    assert result.not_checked == ()
    assert ("index.ts", "execute") in {(c.before.path, c.before.name) for c in result.changes}
    old = "function run(a:number) {} const execute = run; export {execute};"
    result = delta(old, old.replace("a:number", "a:number,b:number"), "index.ts")
    assert result.not_checked == ()
    assert {c.before.name for c in result.changes} == {"run", "execute"}


def test_complete_method_and_constructor_overloads():
    old = (
        "export class C { constructor(a:number); constructor(a:string); constructor("
        "a:any) {} run(a:number):void; run(a:string):void; run(a:any):void {} }"
    )
    new = old.replace("constructor(a:string); ", "").replace("run(a:string):void; ", "")
    result = delta(old, new, "lib.ts")
    assert result.not_checked == ()
    changes = {c.before.name: c for c in result.changes}
    assert {"C", "C.constructor", "C.run"} <= changes.keys()
    assert all("overload_changed" in changes[name].reasons for name in ("C", "C.constructor", "C.run"))


def test_complete_python_qualified_type_alias_and_dataclass():
    old = "import typing as t\nChoice: t.TypeAlias = int | str\n"
    assert delta(old, old.replace("int | str", "int")).changes[0].before.kind == "type"
    old = "import dataclasses as dc\n@dc.dataclass\nclass C:\n a: int\n"
    result = delta(old, old + " b: int\n")
    assert result.not_checked == ()
    assert "required_parameter_added" in result.changes[0].reasons


def test_complete_vue_ignores_template_scripts_and_checks_both_real_scripts():
    old = "<template><script>function fake(a) {}</script></template><script>function run(a) {}</script>"
    result = delta(old, old.replace("fake(a)", "fake(a,b)"), "lib.vue")
    assert result.state == "unchanged"
    assert result.changes == result.not_checked == ()
    old = (
        '<script lang="ts">export function run(a:number) {}</script><script setup la'
        'ng="ts">function setup(a:number) {}</script>'
    )
    new = old.replace("run(a:number)", "run(a:number,b:number)").replace(
        "setup(a:number)", "setup(a:number,b:number)"
    )
    result = delta(old, new, "lib.vue")
    assert result.not_checked == ()
    assert {c.before.name for c in result.changes} == {"run", "setup"}


def test_complete_opaque_export_decorator_and_generated_type_are_unknown():
    for path, old, new in (
        ("lib.js", "module.exports = make(1)", "module.exports = make(2)"),
        ("lib.py", "run = factory(1)", "run = factory(2)"),
    ):
        assert delta(old, new, path).state == "not_checked"


def test_complete_same_names_with_different_bodies_are_not_renames():
    result = delta("class Old { run() {return 1} }", "class New { run() {return 2} }", "lib.js")
    assert result.renames == ()


def test_unchanged_decorator_with_new_method_does_not_add_uncertainty():
    # Cặp TS này được giữ từ ca decorator cũ, theo quy tắc mới của đề bài.
    result = compare_interfaces(
        {"lib.ts": "@decorate class C {}"},
        {"lib.ts": "@decorate class C {run(a:number) {}}"},
        syntax_parser=boxed_parser,
    )
    assert result.state == "unchanged"
    assert result.not_checked == ()
    assert result.changes == ()


@pytest.mark.parametrize(
    "path",
    [
        "web/src/lib/studio-client.ts",
        "web/src/lib/api/api-client.ts",
        "web/src/lib/fixture/fixture-client.ts",
    ],
)
def test_real_client_errors_do_not_hide_other_declarations(path, syntax_parser):
    source = Path(path).read_text()
    before = source + "\nexport function impactProbe(a:number):void {}\n"
    after = source + "\nexport function impactProbe(a:number,b:number):void {}\n"
    result = compare_interfaces({path: before}, {path: after}, syntax_parser=syntax_parser)
    assert any(c.before.name == "impactProbe" for c in result.changes)
    assert not any(r.code == "syntax_error" and r.name is None for r in result.not_checked)


def test_import_type_text_in_string_is_not_a_parser_error(syntax_parser):
    source = "export function run(a:number):string { return \"import('x').Name\"; }"
    result = compare_interfaces(
        {"lib.ts": source},
        {"lib.ts": source.replace("a:number", "a:number,b:number")},
        syntax_parser=syntax_parser,
    )
    assert [c.before.name for c in result.changes] == ["run"]
    assert result.not_checked == ()


def test_error_in_method_does_not_hide_sibling_method(syntax_parser):
    source = "export class Client { bad(a:import('x').Name):void {} good(a:number):void {} }"
    result = compare_interfaces(
        {"lib.ts": source},
        {"lib.ts": source.replace("good(a:number)", "good(a:number,b:number)")},
        syntax_parser=syntax_parser,
    )
    assert [c.before.name for c in result.changes] == ["Client.good"]
    assert [(r.name, r.code) for r in result.not_checked] == [("Client.bad", "syntax_error")]
