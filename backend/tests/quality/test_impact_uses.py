"""Chứng cứ nơi dùng lấy từ các commit Git thật, map chỉ gợi ý."""

import subprocess
from pathlib import Path
from typing import cast

import pytest

from aegisflow.quality import impact
from aegisflow.quality.scripts import load_scripts
from aegisflow.runtime.code_graph import QueryItem, QueryResult
from aegisflow.runtime.docker import Docker


@pytest.fixture
def repository(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return (
            subprocess.check_output(("git", "-C", str(repo), *args), stderr=subprocess.DEVNULL)
            .decode()
            .strip()
        )

    git("init", "-q")
    git("config", "user.name", "Impact test")
    git("config", "user.email", "impact@example.invalid")

    def commit(files):
        for path, source in files.items():
            target = repo / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(source)
        git("add", ".")
        git("commit", "-qm", "fixture")
        return git("rev-parse", "HEAD")

    return repo, commit


def check(repository, old, new, **kwargs):
    repo, _ = repository
    return impact.check_impact(
        repo,
        repo.parent / "data",
        "repository",
        old,
        new,
        install="impact-tests",
        allowed_files=("*.py",),
        **kwargs,
    )


def test_three_callers_two_fixed_and_before_map(repository):
    repo, commit = repository
    before = {
        "lib.py": "def run(a): pass\n",
        **{f"{n}.py": "from lib import run\nrun(1)\n" for n in ("a", "b", "c")},
    }
    old = commit(before)
    new = commit(
        {
            "lib.py": "def run(a,b): pass\n",
            "a.py": "from lib import run\nrun(1,2)\n",
            "b.py": "from lib import run\nrun(1,2)\n",
        }
    )
    calls = []

    def ask(actual_repo, data_dir, repository, sha, questions, **kwargs):
        calls.append((actual_repo, sha, questions, kwargs))
        return tuple(
            QueryResult(
                state="found", items=tuple(QueryItem(path=f"{n}.py", line=2) for n in ("a", "b", "c"))
            )
            for _ in questions
        )

    result = check(repository, old, new, ask=ask)
    assert result.state == "broken" and result.code == "impact_unresolved"
    assert [(p.path, p.line, p.name, p.reason) for p in result.places if p.state == "broken"] == [
        ("c.py", 2, "run", "missing_argument")
    ]
    assert result.counts.fixed == 2
    assert calls[0][0:2] == (repo, old)
    assert calls[0][2] == (("callers", "run"), ("tests", "run"))
    assert 0 < calls[0][3]["deadline_s"] <= 60


def test_real_git_impact_fails_verify_and_keeps_ordinary_tests(repository):
    from aegisflow.contracts.artifacts import Verify
    from aegisflow.execution.checks import run_verify
    from aegisflow.execution.task_source import TaskSource
    from tests.orchestration.test_checks import inputs, receipt

    repo, commit = repository
    old = commit(
        {
            "lib.py": "def run(a): pass\n",
            **{f"{n}.py": "from lib import run\nrun(1)\n" for n in ("a", "b", "c")},
        }
    )
    new = commit(
        {
            "lib.py": "def run(a,b): pass\n",
            **{f"{n}.py": "from lib import run\nrun(1,2)\n" for n in ("a", "b")},
        }
    )
    args = inputs(task=True)
    args.update(
        clone=repo, source=TaskSource(start_sha=old, work_sha=new, seed=None, handoffs={}, seed_dropped=False)
    )
    ordinary = []

    def checks(*a, **kw):
        ordinary.append(kw["scripts"])
        return receipt()

    outcome = run_verify(**args, checks=checks, impact=lambda before, after: check(repository, before, after))
    report = Verify.model_validate_json(outcome.outputs["verify.json"])
    assert not report.passed
    assert ordinary == [args["scripts"]]
    assert report.impact is not None
    assert [(p.path, p.line) for p in report.impact.places if p.state == "broken"] == [("c.py", 2)]
    from aegisflow.orchestration.outputs import verdict

    assert verdict({"verify": report.model_dump(mode="json")}) is not None


def test_removed_function_no_map_and_scope(repository):
    _, commit = repository
    old = commit({"lib.py": "def run(a): pass\n", "web/use.py": "from lib import run\nrun(1)\n"})
    new = commit({"lib.py": "# removed\n"})
    result = check(
        repository,
        old,
        new,
        ask=lambda *a, **k: tuple(QueryResult(state="failed", code="graph_off") for _ in a[4]),
    )
    assert result.mode == "without_map"
    assert [(p.path, p.line, p.state, p.reason, p.action) for p in result.places] == [
        ("web/use.py", 2, "broken", "removed", "ask_owner")
    ]
    assert result.code == "impact_unresolved"


@pytest.mark.parametrize(
    "body",
    [
        "from other import run\nrun(1)\n",
        "# run(1)\ns = 'run(1)'\n",
        "from lib import run\ndef f(run):\n run(1)\n",
    ],
)
def test_unrelated_name_comments_strings_and_shadowing(repository, body):
    _, commit = repository
    old = commit({"lib.py": "def run(a): pass\n", "other.py": "def run(a): pass\n", "use.py": body})
    new = commit({"lib.py": "def run(a,b): pass\n"})
    result = check(repository, old, new, ask=None)
    assert result.counts.broken == 0
    assert not result.places


@pytest.mark.parametrize(
    ("signature", "call", "state", "reason"),
    [
        ("a,b", "run(a=1)", "broken", "missing_argument"),
        ("a,b=2", "run(1)", "checked", "call_fits"),
        ("a", "run(1,2)", "broken", "too_many_arguments"),
        ("a", "run(old=1)", "broken", "unexpected_keyword"),
        ("b,a", "run(1,2)", "unknown", "positional_reordered"),
        ("a,b", "run(*values)", "unknown", "dynamic_arguments"),
        ("a,b", "run(1,**values)", "unknown", "dynamic_arguments"),
    ],
)
def test_call_binding(repository, signature, call, state, reason):
    _, commit = repository
    old_signature = "a,old=0" if signature in {"a", "a,b=2"} else "a,b" if signature == "b,a" else "a"
    old = commit({"lib.py": f"def run({old_signature}): pass\n", "use.py": f"from lib import run\n{call}\n"})
    new = commit({"lib.py": f"def run({signature}): pass\n"})
    result = check(repository, old, new, ask=None)
    assert [(p.state, p.reason) for p in result.places] == [(state, reason)]


def test_self_method_reexport_and_module_alias(repository):
    _, commit = repository
    old = commit(
        {
            "pkg/lib.py": "class Service:\n def run(self,a): pass\n def use(self): self.run(1)\n",
            "pkg/__init__.py": "from .lib import Service\n",
            "use.py": "import pkg.lib as lib\nlib.Service().run(1)\n",
        }
    )
    new = commit({"pkg/lib.py": "class Service:\n def run(self,a,b): pass\n def use(self): self.run(1)\n"})
    result = check(repository, old, new, ask=None)
    assert {(p.path, p.line) for p in result.places if p.state == "broken"} == {
        ("pkg/lib.py", 3),
        ("use.py", 2),
    }


def test_deadline_and_internal_error_never_ok(repository):
    _, commit = repository
    old = commit({"lib.py": "def run(a): pass\n", "use.py": "from lib import run\nrun(1)\n"})
    new = commit({"lib.py": "def run(a,b): pass\n"})
    result = check(repository, old, new, deadline_s=0)
    assert result.state == "not_checked" and "deadline" in result.reasons

    def fail(*args, **kwargs):
        raise RuntimeError("untrusted details")

    result = check(repository, old, new, ask=fail)
    assert result.state == "not_checked" and "internal_error" in result.reasons
    assert "untrusted" not in result.model_dump_json()


def test_no_interface_change_does_not_ask(repository):
    _, commit = repository
    old = commit({"lib.py": "def run(a): return 1\n"})
    new = commit({"lib.py": "def run(a): return 2\n"})

    def fail(*a, **k):
        raise AssertionError("No question")

    result = check(repository, old, new, ask=fail)
    assert result.state == "ok" and result.places == ()


def test_unknown_without_users_counted_not_listed(repository):
    _, commit = repository
    old = commit({"lib.py": "@old\ndef run(a): pass\n"})
    new = commit({"lib.py": "@new\ndef run(a): pass\n"})
    result = check(repository, old, new, ask=None)
    assert result.state == "not_checked"
    assert result.counts.not_checked == 1 and result.places == ()


@pytest.fixture
def syntax_parser():
    import os

    from aegisflow.runtime.code_graph import parse_sources

    image = os.environ.get("YUCREW_GRAPH_TEST_IMAGE")
    if image is None:
        pytest.skip("Cần YUCREW_GRAPH_TEST_IMAGE để kiểm grammar thật")
    digest = subprocess.check_output(
        ("docker", "image", "inspect", "--format", "{{.Id}}", image), text=True
    ).strip()
    cache = {}

    def parse(sources):
        missing = tuple(dict.fromkeys(s for s in sources if s not in cache))
        if missing:
            cache.update(
                zip(missing, parse_sources(missing, image=digest, install="impact-parser-tests"), strict=True)
            )
        return tuple(cache[s] for s in sources)

    return parse


@pytest.mark.parametrize(
    ("path", "definition", "changed", "caller", "source"),
    [
        (
            "lib.ts",
            "export function run(a:number):void {}",
            "export function run(a:number,b:number):void {}",
            "use.ts",
            "import {run as execute} from './index';\nexecute(1);\n",
        ),
        (
            "lib.js",
            "export function run(a) {}",
            "export function run(a,b) {}",
            "use.js",
            "import {run} from './lib';\nrun(1);\n",
        ),
        (
            "lib.ts",
            "export function run(a:number):void {}",
            "export function run(a:number,b:number):void {}",
            "use.vue",
            "<template>run(1)</template>\n<script setup lang='ts'>\n"
            "import {run} from './lib';\nrun(1);\n</script>",
        ),
        (
            "src/lib.rs",
            "pub fn run(a:i32) {}",
            "pub fn run(a:i32,b:i32) {}",
            "src/main.rs",
            "use crate::run;\nfn main() { run(1); }\n",
        ),
    ],
)
def test_grammar_confirms_real_call(repository, syntax_parser, path, definition, changed, caller, source):
    _, commit = repository
    files = {path: definition, caller: source}
    if path == "lib.ts":
        files["index.ts"] = "export {run} from './lib';"
    old = commit(files)
    new = commit({path: changed})
    result = check(repository, old, new, ask=None, syntax_parser=syntax_parser)
    broken = [(p.path, p.line) for p in result.places if p.state == "broken"]
    assert broken == [(caller, 4 if caller.endswith(".vue") else 2)]


def test_map_is_hint_not_evidence_and_fallback_finds_omission(repository):
    _, commit = repository
    old = commit(
        {
            "lib.py": "def run(a): pass\n",
            "other.py": "def run(a): pass\n",
            "wrong.py": "from other import run\nrun(1)\n",
            "real.py": "from lib import run\nrun(1)\n",
        }
    )
    new = commit({"lib.py": "def run(a,b): pass\n"})
    result = check(
        repository,
        old,
        new,
        ask=lambda *a, **k: tuple(
            QueryResult(
                state="found", items=(QueryItem(path="wrong.py", line=500), QueryItem(path="gone.py", line=1))
            )
            for _ in a[4]
        ),
    )
    assert [(p.path, p.line) for p in result.places if p.state == "broken"] == [("real.py", 2)]


def test_map_deadline_budget_and_truncation(repository, monkeypatch):
    _, commit = repository
    old = commit({"lib.py": "def run(a): pass\n", "use.py": "from lib import run\n" + "run(1)\n" * 105})
    new = commit({"lib.py": "def run(a,b): pass\n"})
    result = check(repository, old, new, ask=None)
    assert len(result.places) == 100 and result.truncated
    assert result.counts.broken == 105
    now = [0.0]
    monkeypatch.setattr(impact.time, "monotonic", lambda: now[0])

    def ask(*args, **kwargs):
        assert kwargs["deadline_s"] == 60
        now[0] = 61
        assert kwargs["stop"]()
        return (QueryResult(state="no_match"),)

    result = check(repository, old, new, ask=ask)
    assert result.state == "not_checked" and "deadline" in result.reasons


def test_truncated_artifact_keeps_broken_before_fixed_places(repository):
    _, commit = repository
    old = commit(
        {
            "lib.py": "def run(a): pass\n",
            "z.py": "from lib import run\nrun(1)\n",
            **{f"a{n}.py": "from lib import run\nrun(1)\n" for n in range(101)},
        }
    )
    new = commit(
        {
            "lib.py": "def run(a,b): pass\n",
            **{f"a{n}.py": "from lib import run\nrun(1,2)\n" for n in range(101)},
        }
    )
    result = check(repository, old, new)
    assert result.truncated and len(result.places) == 100
    assert result.counts.fixed == 101 and result.counts.broken == 1
    assert [(p.path, p.line) for p in result.places if p.state == "broken"] == [("z.py", 2)]


def test_dynamic_call_still_fails_ordinary_test(repository):
    repo, commit = repository
    old = commit({"lib.py": "def run(a): pass\n", "use.py": "import lib\ngetattr(lib, 'run')(1)\n"})
    new = commit({"lib.py": "def run(a,b): pass\n"})
    result = check(repository, old, new, ask=None)
    assert result.counts.broken == 0
    import sys

    ordinary = subprocess.run((sys.executable, "use.py"), cwd=repo, capture_output=True)
    assert ordinary.returncode != 0
    assert b"TypeError" in ordinary.stderr


def test_changed_file_does_not_mark_unchanged_call_fixed(repository):
    _, commit = repository
    old = commit(
        {"lib.py": "def run(a,old=0): pass\n", "use.py": "from lib import run\nrun(1)\nrun(1,old=2)\n"}
    )
    new = commit({"lib.py": "def run(a,b=2): pass\n", "use.py": "from lib import run\nrun(1)\nrun(1,b=2)\n"})
    result = check(repository, old, new, ask=None)
    assert [(p.line, p.state) for p in result.places] == [(2, "checked"), (3, "fixed")]


def test_unbound_method_and_import_alias(repository):
    _, commit = repository
    old = commit(
        {
            "lib.py": "class Service:\n def run(self,a): pass\n",
            "use.py": "from lib import Service as S\nS.run(None,1)\n",
        }
    )
    new = commit({"lib.py": "class Service:\n def run(self,a,b): pass\n"})
    result = check(repository, old, new, ask=None)
    assert [(p.path, p.line, p.state, p.reason) for p in result.places] == [
        ("use.py", 2, "broken", "missing_argument")
    ]


def test_removed_reference_without_call(repository):
    _, commit = repository
    old = commit({"lib.py": "def run(a): pass\n", "use.py": "from lib import run\ncallback = run\n"})
    new = commit({"lib.py": "# removed\n"})
    result = check(repository, old, new, ask=None)
    assert [(p.path, p.line, p.state, p.reason) for p in result.places] == [
        ("use.py", 2, "broken", "removed")
    ]


def test_typescript_member_use_requires_type_binding(repository, syntax_parser):
    _, commit = repository
    old = commit(
        {
            "lib.ts": "export interface Payload { name:string }",
            "use.ts": "import {Payload} from './lib';\nfunction read(p:Payload) { return p.name; }\n",
            "other.ts": "interface Other { name:string }\nfunction read(p:Other) { return p.name; }",
        }
    )
    new = commit({"lib.ts": "export interface Payload { label:string }"})
    result = check(repository, old, new, ask=None, syntax_parser=syntax_parser)
    assert [(p.path, p.line, p.state, p.reason) for p in result.places if p.state == "broken"] == [
        ("use.ts", 2, "broken", "member_removed")
    ]


def test_git_reads_disable_lazy_network_and_global_configuration(repository, monkeypatch):
    _, commit = repository
    old = commit({"lib.py": "def run(a): return 1\n"})
    new = commit({"lib.py": "def run(a): return 2\n"})
    original = impact.subprocess.run
    seen = []

    def run(*args, **kwargs):
        seen.append(kwargs.get("env", {}))
        return original(*args, **kwargs)

    monkeypatch.setattr(impact.subprocess, "run", run)
    result = check(repository, old, new, ask=None)
    assert result.state == "ok"
    assert seen and all(
        e.get("GIT_NO_LAZY_FETCH") == "1" and e.get("GIT_CONFIG_GLOBAL") == "/dev/null" for e in seen
    )


def test_busy_map_does_not_wait_or_ask(repository):
    from aegisflow.runtime.code_graph import graph_access

    repo, commit = repository
    old = commit({"lib.py": "def run(a): pass\n", "use.py": "from lib import run\nrun(1)\n"})
    new = commit({"lib.py": "def run(a,b): pass\n"})

    def forbidden(*args, **kwargs):
        raise AssertionError("Không hỏi map đang khóa")

    with graph_access(repo.parent / "data", exclusive=True, wait=False):
        result = check(repository, old, new, ask=forbidden)
    assert result.mode == "without_map" and result.code == "impact_unresolved"
    assert "graph_busy" in result.reasons
    assert [(p.path, p.line) for p in result.places if p.state == "broken"] == [("use.py", 2)]


def test_removed_same_module_function_is_confirmed(repository):
    _, commit = repository
    old = commit({"lib.py": "def run(a): pass\ndef use(): run(1)\n"})
    new = commit({"lib.py": "def use(): run(1)\n"})
    result = check(repository, old, new)
    assert [(p.path, p.line, p.state, p.reason) for p in result.places] == [
        ("lib.py", 1, "broken", "removed")
    ]


def test_unknown_interface_with_user_has_place_reason(repository):
    _, commit = repository
    old = commit({"lib.py": "@old\ndef run(a): pass\n", "use.py": "from lib import run\nrun(1)\n"})
    new = commit({"lib.py": "@new\ndef run(a): pass\n"})
    result = check(repository, old, new)
    assert result.state == "not_checked"
    assert result.counts.not_checked == 1
    assert [(p.path, p.line, p.state, p.reason) for p in result.places] == [
        ("use.py", 2, "unknown", "interface_not_checked")
    ]


def test_map_exception_falls_back_to_real_files(repository):
    _, commit = repository
    old = commit({"lib.py": "def run(a): pass\n", "use.py": "from lib import run\nrun(1)\n"})
    new = commit({"lib.py": "def run(a,b): pass\n"})

    def unavailable(*args, **kwargs):
        raise OSError("untrusted details")

    result = check(repository, old, new, ask=unavailable)
    assert result.mode == "without_map" and result.code == "impact_unresolved"
    assert [(p.path, p.line, p.state) for p in result.places] == [("use.py", 2, "broken")]
    assert "untrusted" not in result.model_dump_json()


def test_redirected_reexport_does_not_reference_changed_function(repository):
    _, commit = repository
    old = commit(
        {
            "pkg/lib.py": "def run(a): pass\n",
            "pkg/other.py": "def run(a): pass\n",
            "pkg/__init__.py": "from .lib import run\n",
            "use.py": "from pkg import run\nrun(1)\n",
        }
    )
    new = commit({"pkg/lib.py": "def run(a,b): pass\n", "pkg/__init__.py": "from .other import run\n"})
    result = check(repository, old, new)
    assert not any(p.path == "use.py" and p.state == "broken" for p in result.places)


def test_removed_typescript_same_module_function(repository, syntax_parser):
    _, commit = repository
    old = commit({"lib.ts": "export function run(a:number):void {}\nrun(1);\n"})
    new = commit({"lib.ts": "run(1);\n"})
    result = check(repository, old, new, syntax_parser=syntax_parser)
    assert [(p.path, p.line, p.state, p.reason) for p in result.places] == [
        ("lib.ts", 1, "broken", "removed")
    ]


def test_unreadable_declaration_with_user_is_unknown(repository, syntax_parser):
    _, commit = repository
    old = commit(
        {
            "lib.ts": "export function run(a:import('x').Name):void {}",
            "use.ts": "import {run} from './lib';\nrun(value);\n",
        }
    )
    new = commit({"lib.ts": "export function run(a:import('y').Name):void {}"})
    result = check(repository, old, new, syntax_parser=syntax_parser)
    assert result.state == "not_checked" and result.counts.not_checked >= 1
    assert [(p.path, p.line, p.state, p.reason) for p in result.places] == [
        ("use.ts", 2, "unknown", "interface_not_checked")
    ]


def test_history_script_counts_confirmed_broken(repository, monkeypatch, capsys):
    import runpy
    import sys
    from pathlib import Path

    repo, commit = repository
    commit({"lib.py": "def run(a): pass\n", "use.py": "from lib import run\nrun(1)\n"})
    commit({"lib.py": "def run(a,b): pass\n"})
    script = Path(__file__).resolve().parents[3] / "scripts" / "impact-history.py"
    monkeypatch.setattr("aegisflow.orchestration.graph_cycle.image_digest", lambda _: "sha256:" + "a" * 64)
    monkeypatch.chdir(repo)
    monkeypatch.setattr(
        sys, "argv", [str(script), "--image", "local", "--count", "1", "--output", "/dev/null", "--uses"]
    )
    runpy.run_path(str(script), run_name="__main__")
    report = capsys.readouterr().out
    assert "broken=1" in report and "use.py:2 run missing_argument" in report


def test_python_change_does_not_parse_unrelated_typescript(repository):
    _, commit = repository
    old = commit(
        {
            "lib.py": "def run(a): pass\n",
            "use.py": "from lib import run\nrun(1)\n",
            "web.ts": "export function run(a:number):void {} run(1);",
        }
    )
    new = commit({"lib.py": "def run(a,b): pass\n"})
    batches = []

    def parser(sources):
        batches.append(sources)
        return (None,) * len(sources)

    result = check(repository, old, new, syntax_parser=parser)
    assert [(p.path, p.line) for p in result.places if p.state == "broken"] == [("use.py", 2)]
    assert batches == []


def test_positional_only_name_can_be_captured_by_kwargs(repository):
    _, commit = repository
    old = commit(
        {
            "lib.py": "def run(a,/,old=0,**kw): pass\n",
            "use.py": "from lib import run\nrun(1,a=2)\n",
        }
    )
    new = commit({"lib.py": "def run(a,/,**kw): pass\n"})
    result = check(repository, old, new)
    assert [(p.state, p.reason) for p in result.places] == [("checked", "call_fits")]


def test_inherited_dynamic_constructor_is_not_a_broken_call(repository):
    import sys

    repo, commit = repository
    old = commit(
        {
            "base.py": "class Base:\n def __init__(self,**data): self.__dict__.update(data)\n",
            "lib.py": "from base import Base\nclass Payload(Base):\n value:int\n",
            "use.py": "from lib import Payload\nPayload(value=1,extra=2)\n",
        }
    )
    new = commit({"lib.py": "from base import Base\nclass Payload(Base):\n value:int\n extra:int\n"})
    result = check(repository, old, new)
    assert result.counts.broken == 0
    assert [(p.path, p.line, p.state, p.reason) for p in result.places] == [
        ("use.py", 2, "unknown", "constructor_not_checked")
    ]
    ordinary = subprocess.run((sys.executable, "use.py"), cwd=repo, capture_output=True)
    assert ordinary.returncode == 0


def test_moved_function_imported_at_old_module_is_not_removed_use(repository):
    _, commit = repository
    old = commit({"lib.py": "def run(a): pass\n", "use.py": "from lib import run\nrun(1)\n"})
    new = commit({"lib.py": "from moved import run\n", "moved.py": "def run(a): pass\n"})
    result = check(repository, old, new)
    assert result.counts.broken == 0


def test_after_definition_does_not_follow_before_import_binding(repository):
    _, commit = repository
    old = commit(
        {
            "lib.py": "def run(a): pass\n",
            "other.py": "from lib import run\n",
            "use.py": "from other import run\nrun(1)\n",
        }
    )
    new = commit({"lib.py": "# removed\n", "other.py": "def run(a): pass\n"})
    result = check(repository, old, new)
    assert result.counts.broken == 0


def test_unchanged_custom_decorator_can_adapt_arguments(repository):
    import sys

    repo, commit = repository
    source = (
        "def adaptable(fn):\n def wrapper(*args,**kwargs): return None\n return wrapper\n"
        "@adaptable\ndef run(a): pass\n"
    )
    old = commit({"lib.py": source, "use.py": "from lib import run\nrun(1)\n"})
    new = commit({"lib.py": source.replace("def run(a)", "def run(a,b)")})
    result = check(repository, old, new)
    assert [(p.path, p.line, p.state, p.reason) for p in result.places] == [
        ("use.py", 2, "unknown", "decorator_not_checked")
    ]
    ordinary = subprocess.run((sys.executable, "use.py"), cwd=repo, capture_output=True)
    assert ordinary.returncode == 0


@pytest.mark.parametrize("failure", (RuntimeError, impact._ImpactDeadline))
def test_partial_check_error_never_returns_failure_code(repository, monkeypatch, failure):
    _, commit = repository
    old = commit(
        {
            "lib.py": "def run(a): pass\n",
            "a.py": "from lib import run\nrun(1)\n",
            "b.py": "from lib import run\nrun(1)\n",
        }
    )
    new = commit({"lib.py": "def run(a,b): pass\n"})
    original = impact._PythonUses.uses

    def uses(self, path):
        if path == "b.py":
            raise failure()
        return original(self, path)

    monkeypatch.setattr(impact._PythonUses, "uses", uses)
    result = check(repository, old, new)
    assert result.counts.broken == 1
    assert result.state == "not_checked" and result.code is None
    assert ("deadline" if failure is impact._ImpactDeadline else "internal_error") in result.reasons


@pytest.mark.parametrize("files", (1, 130))
def test_history_reuses_identical_parser_sources_across_commits(repository, monkeypatch, files):
    import runpy
    import sys
    from pathlib import Path

    repo, commit = repository
    for count in (1, 2, 3):
        parameters = ",".join(f"p{n}:number" for n in range(count))
        commit({f"lib-{n}.ts": f"export function run{n}({parameters}):void {{}}" for n in range(files)})
    script = Path(__file__).resolve().parents[3] / "scripts" / "impact-history.py"
    seen = []

    def parse(sources, **kwargs):
        seen.extend(sources)
        return tuple(impact.SyntaxNode(kind="program", text=None, line=1) for _ in sources)

    from aegisflow.runtime import code_graph

    monkeypatch.setattr(code_graph, "parse_sources", parse)
    monkeypatch.setattr("aegisflow.orchestration.graph_cycle.image_digest", lambda _: "sha256:" + "a" * 64)
    monkeypatch.chdir(repo)
    monkeypatch.setattr(
        sys, "argv", [str(script), "--image", "local", "--count", "2", "--output", "/dev/null"]
    )
    runpy.run_path(str(script), run_name="__main__")
    assert len(seen) == len(set(seen)) == 3 * files


@pytest.mark.parametrize("state", ["none_found", "no_match", "ambiguous"])
def test_map_that_answers_nothing_still_counts_as_asked(repository, state):
    _, commit = repository
    old = commit({"lib.py": "def run(a): pass\n", "use.py": "from lib import run\nrun(1)\n"})
    new = commit({"lib.py": "def run(a,b): pass\n"})
    result = check(repository, old, new, ask=lambda *a, **k: tuple(QueryResult(state=state) for _ in a[4]))
    assert result.mode == "map" and "without_map" not in result.reasons
    assert [(p.path, p.line) for p in result.places if p.state == "broken"] == [("use.py", 2)]


def test_import_target_is_found_by_unique_path_ending_only():
    from aegisflow.quality.impact import _Files, _target

    files = _Files({"src/pkg/lib.py": "", "a/pkg2/__init__.py": "", "b/two.py": "", "c/two.py": ""})
    assert _target("py:pkg.lib::run", "x.py", files) == ("src/pkg/lib.py", "run")
    assert _target("py:pkg2::run", "x.py", files) == ("a/pkg2/__init__.py", "run")
    assert _target("py:two::run", "x.py", files) is None
    assert _target("py:g.lib::run", "x.py", files) is None


def test_related_tests_are_batched_confirmed_and_bounded(repository):
    _, commit = repository
    old = commit({"lib.py": "def run(a): pass", "tests/test_run.py": "def test_run(): pass"})
    new = commit({"lib.py": "def run(a,b): pass"})
    calls = []

    def ask(repo, data, repository, sha, questions, **kwargs):
        calls.append((sha, questions))
        return tuple(
            QueryResult(state="found", items=(QueryItem(path="tests/test_run.py"), QueryItem(path="gone.py")))
            if kind == "tests"
            else QueryResult(state="none_found")
            for kind, _ in questions
        )

    result = check(repository, old, new, ask=ask)
    assert result.tests == ("tests/test_run.py",)
    assert calls == [(old, (("callers", "run"), ("tests", "run")))]


def test_python_new_edge_survives_old_map_cycle_and_request_recheck(repository):
    _, commit = repository
    old = commit({"a.py": "import b", "b.py": "pass", "c.py": "pass"})
    new = commit({"b.py": "import a\nimport c", "c.py": "import b"})
    calls = []

    def ask(repo, data, repository, sha, questions, **kwargs):
        calls.append((sha, questions))
        cycles = (
            (("a.py", "b.py", "a.py"),)
            if sha == old
            else (("b.py", "a.py", "b.py"), ("c.py", "b.py", "c.py"))
        )
        return (QueryResult(state="found", items=tuple(QueryItem(paths=c) for c in cycles)),)

    result = check(repository, old, new, ask=ask)
    assert result.new_cycles == (("a.py", "b.py"), ("b.py", "c.py"))
    assert result.code is None
    assert calls[-2:] == [(old, (("cycles", None),)), (new, (("cycles", None),))]
    # Lượt request gọi lại cùng phép so, không dùng kết quả chưa sẵn của lượt task.
    retry = check(repository, old, new, ask=ask)
    assert retry.new_cycles == result.new_cycles


def test_unready_map_still_checks_python_cycles(repository):
    _, commit = repository
    old = commit({"a.py": "pass", "b.py": "pass"})
    new = commit({"a.py": "import b", "b.py": "import a"})
    result = check(repository, old, new)
    assert result.new_cycles == (("a.py", "b.py"),)
    assert result.state == "ok" and result.code is None


def test_api_without_frontend_parser_is_never_safe(repository):
    _, commit = repository
    old = commit({"api.py": "@router.get('/old')\ndef read(): pass", "web/client.ts": "fetch('/old')"})
    new = commit({"api.py": "@router.get('/new')\ndef read(): pass"})
    result = check(repository, old, new)
    assert "front_end_not_checked" in result.reasons
    assert result.state == "not_checked"


@pytest.mark.parametrize("change", ("path", "method", "field"))
def test_api_web_real_grammar(repository, syntax_parser, change):
    _, commit = repository
    api = "class User:\n name: str\n@router.get('/users', response_model=User)\ndef read(): pass\n"
    old = commit(
        {
            "api.py": api,
            "web/types.ts": "export interface User {name: string}",
            "web/client.ts": (
                "import {User} from './types';\nfetch('/users');\nfunction show(u:User) {return u.name}\n"
            ),
            "web/noise.ts": "// fetch('/users')\nconst s = 'u.name';\n",
        }
    )
    changed = (
        api.replace("'/users'", "'/people'")
        if change == "path"
        else api.replace("router.get", "router.post")
        if change == "method"
        else api.replace("name: str", "label: str")
    )
    new = commit({"api.py": changed})
    result = check(repository, old, new, syntax_parser=syntax_parser)
    broken = [p for p in result.places if p.state == "broken" and p.path.startswith("web/")]
    assert [(p.path, p.line, p.action) for p in broken] == [
        ("web/client.ts", 3 if change == "field" else 2, "ask_owner")
    ]
    assert result.code == "impact_unresolved"


def test_related_commands_only_allow_present_file_runners():
    scripts = load_scripts(Path(__file__).resolve().parents[3])
    selected = impact.related_scripts(scripts, ("tests/test_run.py", "web/a.test.ts", "-bad.py", "../bad.py"))
    assert [s.id for s in selected] == ["related-pytest", "related-vitest"]
    assert selected[0].argv[-1] == "tests/test_run.py"
    assert selected[1].argv[-1] == "web/a.test.ts"
    assert all("bad.py" not in arg for s in selected for arg in s.argv)


def test_related_run_precedes_full_suites_even_when_it_fails(repository, monkeypatch):
    from types import SimpleNamespace

    from aegisflow.context.source_tree import SourceTree
    from aegisflow.contracts.artifacts import VerifyCommand, VerifySuite
    from aegisflow.contracts.entities import Scope
    from aegisflow.quality import runner
    from aegisflow.runtime.sandbox import Grant

    repo, commit = repository
    sha = commit({"tests/test_run.py": "def test_run(): assert False"})
    scripts = load_scripts(Path(__file__).resolve().parents[3])[:1]
    calls = []
    monkeypatch.setattr(runner, "checks_image", lambda d: "image")
    monkeypatch.setattr(runner, "import_tree", lambda *a, **k: SimpleNamespace(volume="volume"))
    monkeypatch.setattr(runner, "build_spec", lambda *a, **k: None)
    monkeypatch.setattr(runner.Sandbox, "start", lambda *a: SimpleNamespace(close=lambda: None))

    def one(docker, box, script, stop):
        calls.append(script)
        failed = script.id.startswith("related-")
        return (
            VerifyCommand(cmd=script.id, exit_code=int(failed), duration_s=0.1, output_tail=""),
            VerifySuite(
                id=script.suite,
                executed=1,
                passed=int(not failed),
                failed=int(failed),
                skipped=0,
                test_ids=(),
            ),
            None,
            "tests_failed" if failed else None,
            (),
        )

    monkeypatch.setattr(runner, "_one", one)
    receipt = runner.run_checks(
        cast(Docker, SimpleNamespace(owned=lambda *a: ())),
        SourceTree(repo, sha),
        scripts=scripts,
        grant=Grant(
            install_id="impact-tests",
            attempt_id="attempt",
            request_id="request",
            generation=1,
            policy_epoch=1,
            writable=False,
        ),
        scope=Scope.TASK,
        snapshot_id="snapshot",
        head_sha=sha,
        stop=lambda: False,
        related_tests=("tests/test_run.py", "missing.py"),
    )
    assert [s.id for s in calls] == ["related-pytest", "pytest"]
    assert calls[0].argv[-1] == "tests/test_run.py"
    assert receipt.verify is not None and not receipt.verify.passed
    assert receipt.failures == (("related-pytest", "tests_failed"),)


def test_api_fixed_route_is_a_fixed_place(repository, syntax_parser):
    _, commit = repository
    old = commit({"api.py": "@router.get('/old')\ndef read(): pass", "web/client.ts": "fetch('/old')"})
    new = commit({"api.py": "@router.get('/new')\ndef read(): pass", "web/client.ts": "fetch('/new')"})
    result = check(repository, old, new, syntax_parser=syntax_parser)
    assert [(p.path, p.state) for p in result.places] == [("web/client.ts", "fixed")]
    assert "front_end_not_checked" not in result.reasons


def test_api_imported_request_and_untyped_read(repository, syntax_parser):
    _, commit = repository
    old = commit(
        {
            "models.py": "class Body:\n name: str\n",
            "api.py": (
                "from models import Body as Input\n@router.post('/users')\ndef create(body:Input): pass"
            ),
            "web/types.ts": "export interface Body { name: string }",
            "web/client.ts": "import {Body} from './types';\nfunction send(body:Body) { return body.name }",
            "web/other.ts": "function show(body) {return body.name}",
        }
    )
    new = commit({"models.py": "class Body:\n label: str\n"})
    result = check(repository, old, new, syntax_parser=syntax_parser)
    assert [(p.path, p.line) for p in result.places if p.state == "broken"] == [("web/client.ts", 2)]


def test_new_cycles_wait_for_neither_map_and_retry_next_verify(repository):
    _, commit = repository
    old = commit({"a.py": "pass", "b.py": "pass"})
    new = commit({"a.py": "import b", "b.py": "import a"})
    ready = False
    calls = []

    def ask(repo, data, repository, sha, questions, **kwargs):
        calls.append(sha)
        if sha == new and not ready:
            return (QueryResult(state="failed", code="graph_not_ready"),)
        return (
            QueryResult(state="found", items=(QueryItem(paths=("a.py", "b.py")),))
            if sha == new
            else QueryResult(state="none_found"),
        )

    first = check(repository, old, new, ask=ask)
    assert first.new_cycles == (("a.py", "b.py"),)
    ready = True
    second = check(repository, old, new, ask=ask)
    assert second.new_cycles == (("a.py", "b.py"),)
    assert calls == [old, new, old, new]


def test_updated_generated_type_does_not_hide_stale_read(repository, syntax_parser):
    _, commit = repository
    old = commit(
        {
            "api.py": "class User:\n name: str\n@router.get('/users', response_model=User)\ndef read(): pass",
            "web/generated.ts": "export interface User { name: string }",
            "web/client.ts": "import {User} from './generated';\nfunction show(u:User) { return u.name }",
        }
    )
    new = commit(
        {
            "api.py": (
                "class User:\n label: str\n@router.get('/users', response_model=User)\ndef read(): pass"
            ),
            "web/generated.ts": "export interface User { label: string }",
        }
    )
    result = check(repository, old, new, syntax_parser=syntax_parser)
    assert [(p.path, p.line) for p in result.places if p.state == "broken"] == [("web/client.ts", 2)]


def test_unknown_client_method_is_not_a_broken_http_call(repository, syntax_parser):
    _, commit = repository
    old = commit({"api.py": "@router.get('/old')\ndef read(): pass", "web/client.ts": "cache.get('/old')"})
    new = commit({"api.py": "@router.get('/new')\ndef read(): pass"})
    result = check(repository, old, new, syntax_parser=syntax_parser)
    assert result.counts.broken == 0
    assert [(p.path, p.state) for p in result.places] == [("web/client.ts", "unknown")]
    assert "front_end_not_checked" in result.reasons


def test_non_python_api_is_explicitly_unchecked(repository):
    _, commit = repository
    old = commit({"api/routes.ts": "router.get('/old', read)", "web/client.ts": "fetch('/old')"})
    new = commit({"api/routes.ts": "router.get('/new', read)"})
    result = check(repository, old, new)
    assert result.state == "not_checked"
    assert "front_end_not_checked" in result.reasons


def test_dynamic_api_path_is_never_safe(repository):
    _, commit = repository
    old = commit(
        {"api.py": "PATH='/old'\n@router.get(PATH)\ndef read(): pass", "web/client.ts": "fetch('/old')"}
    )
    new = commit({"api.py": "PATH='/new'\n@router.get(PATH)\ndef read(): pass"})
    result = check(repository, old, new)
    assert result.state == "not_checked"
    assert "front_end_not_checked" in result.reasons


def test_api_response_type_switch_does_not_remove_surviving_type_fields(repository, syntax_parser):
    _, commit = repository
    api = (
        "class User:\n name: str\nclass Person:\n name: str\n"
        "@router.get('/users', response_model=User)\ndef read(): pass"
    )
    old = commit(
        {
            "api.py": api,
            "web/types.ts": "export interface User {name:string}",
            "web/client.ts": "import {User} from './types'; function show(u:User) {return u.name}",
        }
    )
    new = commit({"api.py": api.replace("response_model=User", "response_model=Person")})
    result = check(repository, old, new, syntax_parser=syntax_parser)
    assert result.counts.broken == 0
    assert "front_end_not_checked" in result.reasons


def test_plain_python_import_cycles_require_both_revisions(repository):
    from aegisflow.runtime.code_graph import QueryResult

    _, commit = repository
    old = commit({"a.py": "import b\n", "b.py": "import a\n", "c.py": "pass\n"})
    new = commit({"b.py": "import a\nimport c\n", "c.py": "import b\n"})

    def ask(*args, **kwargs):
        return tuple(QueryResult(state="none_found") for _ in args[4])

    result = check(repository, old, new, ask=ask)
    assert result.new_cycles == (("b.py", "c.py"),)


def test_python_import_cycles_are_bounded_and_use_unambiguous_modules():
    from aegisflow.quality.impact import _Files, _python_import_cycles

    files = _Files(
        {"pkg/a.py": "import b\n", "pkg/b.py": "import a\n", "x.py": "import y\n", "y.py": "import x\n"}
    )
    cycles, complete = _python_import_cycles(_Files(), files, lambda: 10)
    assert cycles == {("pkg/a.py", "pkg/b.py"), ("x.py", "y.py")}
    assert complete
    shadowed = _Files({"pkg/__init__.py": "b = 1\n", "pkg/b.py": "import a\n", "a.py": "from pkg import b\n"})
    assert _python_import_cycles(_Files(), shadowed, lambda: 10) == ({("a.py", "pkg/b.py")}, True)
    files["broken.py"] = "def broken(\n"
    assert _python_import_cycles(_Files(), files, lambda: 10) == (cycles, False)
    dense = _Files({f"m{i}.py": "\n".join(f"import m{j}" for j in range(6) if j != i) for i in range(6)})
    assert len(_python_import_cycles(_Files(), dense, lambda: 10)[0]) == 15
    assert _python_import_cycles(_Files(), _Files({"a.py": "from . import a\n"}), lambda: 10) == (set(), True)


def test_import_cycle_paths_are_masked(repository):
    from aegisflow.context.projection import mask_secrets
    from aegisflow.runtime.code_graph import QueryResult

    _, commit = repository
    token = "sk" + "-" + "a" * 40
    old = commit({"a.py": "pass\n", f"{token}.py": "pass\n"})
    new = commit({"a.py": f"import {token.replace('-', '_')}\n"})

    # Tên có dấu gạch không phải tên module; kiểm che cả đường dẫn do map trả về.
    def ask(repo, data, identity, sha, questions, **kwargs):
        paths = ("a.py", f"{token}.py", "a.py")
        return tuple(
            QueryResult(state="found", items=(QueryItem(paths=paths),) if sha == new else ())
            for _ in questions
        )

    result = check(repository, old, new, ask=ask)
    if (
        token in result.model_dump_json()
        or mask_secrets(token.encode()).decode() not in result.model_dump_json()
    ):
        pytest.fail("masking_failed", pytrace=False)


def test_new_cycles_resolve_packages_and_ignore_nested_imports(repository):
    _, commit = repository
    old = commit(
        {
            "backend/pkg/a.py": "pass\n",
            "backend/pkg/b.py": "from pkg import a\n",
            "src/x.py": "pass\n",
            "src/y.py": "import x\n",
        }
    )
    new = commit(
        {
            "backend/pkg/a.py": "from . import b\n",
            "src/x.py": "import y\n",
            "nested.py": "def f():\n import nested\n",
        }
    )
    result = check(repository, old, new)
    assert result.new_cycles == (("backend/pkg/a.py", "backend/pkg/b.py"), ("src/x.py", "src/y.py"))


def test_partial_python_keeps_map_and_python_cycles(repository):
    _, commit = repository
    old = commit({"a.py": "pass\n", "b.py": "import a\n", "broken.py": "pass\n"})
    new = commit({"a.py": "import b\n", "broken.py": "def broken(\n"})

    def ask(repo, data, identity, sha, questions, **kwargs):
        return tuple(
            QueryResult(state="found", items=(QueryItem(paths=("m.ts", "n.ts", "m.ts")),))
            if sha == new
            else QueryResult(state="none_found")
            for _ in questions
        )

    result = check(repository, old, new, ask=ask)
    assert result.new_cycles == (("a.py", "b.py"), ("m.ts", "n.ts"))
    assert "cycles_not_checked" in result.reasons


def test_dense_old_cycles_do_not_hide_new_short_cycle(repository):
    _, commit = repository
    old = commit(
        {
            **{f"m{i}.py": "\n".join(f"import m{j}" for j in range(8) if j != i) for i in range(8)},
            "a.py": "pass\n",
            "b.py": "import a\n",
        }
    )
    new = commit({"a.py": "import b\n"})
    result = check(repository, old, new)
    assert result.new_cycles == (("a.py", "b.py"),)


def test_real_repository_history_has_no_new_import_cycle(tmp_path):
    import time

    repo = Path(__file__).resolve().parents[3]
    started = time.monotonic()
    cycles, complete = impact.compare_import_cycles(
        repo,
        tmp_path,
        "repository",
        "ba4d7fb7300940b9931608c5a7510e3c3dc8fc9b",
        "0f36201198d0bf012b7db856d3a626ea7dadf3c1",
        install="impact-tests",
        ask=None,
        remaining=lambda: max(0.01, 9.9 - (time.monotonic() - started)),
    )
    assert cycles == ()
    assert time.monotonic() - started < 10
    assert complete


def test_import_in_module_condition_and_type_checking(repository):
    _, commit = repository
    old = commit({"a.py": "pass\n", "b.py": "import a\n", "c.py": "pass\n"})
    new = commit({"a.py": "if True:\n import b\nif TYPE_CHECKING:\n import c\n", "c.py": "import a\n"})
    result = check(repository, old, new)
    assert result.new_cycles == (("a.py", "b.py"),)


def test_map_cycles_survive_python_deadline(tmp_path, monkeypatch):
    def ask(repo, data, repository, commit, questions, **kwargs):
        items = (QueryItem(paths=("a.ts", "b.ts", "a.ts")),) if commit == "b" * 40 else ()
        return (QueryResult(state="found", items=items),)

    def expired(*args):
        raise impact._ImpactDeadline

    monkeypatch.setattr(impact, "_impact_tree", expired)
    cycles, complete = impact.compare_import_cycles(
        tmp_path,
        tmp_path,
        "repository",
        "a" * 40,
        "b" * 40,
        install="impact-tests",
        ask=ask,
        remaining=lambda: 10,
    )
    assert cycles == (("a.ts", "b.ts"),)
    assert not complete


@pytest.mark.parametrize("error", (impact._ImpactDeadline, RuntimeError))
def test_partial_python_cycles_survive_deadline_or_failure(monkeypatch, error):
    def scan(before, after, remaining, found):
        found.add(("a.py", "b.py"))
        raise error

    monkeypatch.setattr(impact, "_scan_python_import_cycles", scan)
    cycles, complete = impact._python_import_cycles(impact._Files(), impact._Files(), lambda: 10)
    assert cycles == {("a.py", "b.py")}
    assert not complete


def test_missing_git_blob_only_removes_its_own_python_file(monkeypatch, tmp_path):
    from types import SimpleNamespace

    oids = ("a" * 40, "b" * 40)
    replies = iter(
        (
            f"100644 blob {oids[0]}\ta.py\0".encode() + f"100644 blob {oids[1]}\tbroken.py\0".encode(),
            f"4\n{oids[1]} missing\n".encode(),
            f"{oids[0]} blob 4\npass\n".encode() + b"\n",
        )
    )
    monkeypatch.setattr(
        impact.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(stdout=next(replies))
    )
    tree = impact._impact_tree(tmp_path, "c" * 40, lambda: 10)
    assert tree == {"a.py": "pass", "broken.py": "\0" + oids[1]}
    assert impact._python_import_cycles(impact._Files(tree), impact._Files(tree), lambda: 10) == (
        set(),
        False,
    )


def test_new_edges_choose_shortest_cycles_and_ignore_acyclic_edges():
    old = impact._Files({"a.py": "pass", "b.py": "import a", "c.py": "import d", "d.py": "import a"})
    new = impact._Files(
        {
            "a.py": "import b\nimport c",
            "b.py": "import a",
            "c.py": "import d",
            "d.py": "import a",
            "z.py": "import a",
        }
    )
    cycles, complete = impact._python_import_cycles(old, new, lambda: 10)
    assert cycles == {("a.py", "b.py"), ("a.py", "c.py", "d.py")}
    assert complete


def test_missing_map_with_other_languages_keeps_python_cycles(repository):
    _, commit = repository
    old = commit({"a.py": "pass", "b.py": "import a", "page.ts": "export const a = 1"})
    new = commit({"a.py": "import b", "page.ts": "import x from './x'"})
    result = check(repository, old, new)
    assert result.new_cycles == (("a.py", "b.py"),)
    assert "cycles_not_checked" in result.reasons


def test_large_single_cycle_uses_linear_work():
    size = 600
    before = impact._Files({f"m{i}.py": "pass" for i in range(size)})
    after = impact._Files({f"m{i}.py": f"import m{(i + 1) % size}" for i in range(size)})
    calls = 0

    def remaining():
        nonlocal calls
        calls += 1
        return 10

    cycles, complete = impact._python_import_cycles(before, after, remaining)
    assert complete and len(cycles) == 1
    assert len(next(iter(cycles))) == size
    assert calls < 15 * size


def test_cycle_canonicalization_handles_repeated_paths():
    assert impact._cycle_key(("a", "b", "a", "a", "b")) == ("a", "a", "b", "a", "b")
    assert impact._cycle_key(("b", "a", "b")) == ("a", "b")


def test_unreadable_python_file_keeps_other_cycles_in_impact(repository):
    repo, commit = repository
    old = commit({"a.py": "pass", "b.py": "import a", "broken.py": "pass"})
    (repo / "broken.py").write_bytes(bytes((255, 254)))
    new = commit({"a.py": "import b"})
    result = check(repository, old, new)
    assert result.new_cycles == (("a.py", "b.py"),)
    assert "cycles_not_checked" in result.reasons


@pytest.mark.parametrize("error", (TimeoutError, RuntimeError))
def test_map_failure_does_not_discard_python_cycle(repository, error):
    _, commit = repository
    old = commit({"a.py": "pass", "b.py": "import a"})
    new = commit({"a.py": "import b"})

    def ask(*args, **kwargs):
        raise error

    result = check(repository, old, new, ask=ask)
    assert result.new_cycles == (("a.py", "b.py"),)


def test_changed_unparseable_file_reports_cycles_unchecked(repository):
    _, commit = repository
    old = commit({"broken.py": "def before(\n"})
    new = commit({"broken.py": "def after(\n"})
    result = check(repository, old, new)
    assert "cycles_not_checked" in result.reasons


def test_dense_cycle_work_limit_keeps_partial_results_explicit():
    size = 700
    before = impact._Files({f"m{i}.py": "pass" for i in range(size)})
    after = impact._Files({f"m{i}.py": f"import m{(i + 1) % size}" for i in range(size)})
    after["m0.py"] += f"\nimport m{size // 2}"
    before.update({"z0.py": "pass", "z1.py": "pass"})
    after.update({"z0.py": "import z1", "z1.py": "import z0"})
    calls = 0

    def remaining():
        nonlocal calls
        calls += 1
        return 10

    cycles, complete = impact._python_import_cycles(before, after, remaining)
    assert not complete
    assert cycles
    assert ("z0.py", "z1.py") in cycles
    assert all(len(cycle) in (2, size, size // 2 + 1) for cycle in cycles)
    assert calls < 100 * (2 * size + 5) + 15 * size


def test_unmapped_go_change_keeps_python_cycle_and_marks_partial(repository):
    _, commit = repository
    old = commit({"a.py": "pass", "b.py": "import a", "main.go": "package main\n"})
    new = commit({"a.py": "import b", "main.go": "package main\nfunc main() {}\n"})
    result = check(repository, old, new)
    assert result.new_cycles == (("a.py", "b.py"),)
    assert "cycles_not_checked" in result.reasons


def test_unmapped_go_body_change_without_import_is_cycles_unchecked(repository):
    _, commit = repository
    old = commit({"main.go": "package main\nfunc main() {}\n"})
    new = commit({"main.go": "package main\nfunc main() { println(1) }\n"})
    result = check(repository, old, new)
    assert "cycles_not_checked" in result.reasons


def test_oversized_python_blob_is_excluded_without_losing_other_files(monkeypatch, tmp_path):
    from types import SimpleNamespace

    good, large = "a" * 40, "b" * 40
    replies = iter(
        (
            f"100644 blob {good}\ta.py\0".encode() + f"100644 blob {large}\tlarge.py\0".encode(),
            b"4\n1048577\n",
            f"{good} blob 4\npass\n".encode() + b"\n",
        )
    )
    inputs = []

    def run(*args, **kwargs):
        inputs.append(kwargs.get("input"))
        return SimpleNamespace(stdout=next(replies))

    monkeypatch.setattr(impact.subprocess, "run", run)
    tree = impact._impact_tree(tmp_path, "c" * 40, lambda: 10)
    assert tree == {"a.py": "pass", "large.py": "\0" + large}
    assert inputs[-1] == (good + "\n").encode()
    assert impact._python_import_cycles(impact._Files(tree), impact._Files(tree), lambda: 10) == (
        set(),
        False,
    )


@pytest.mark.parametrize("error", (impact._ImpactDeadline, RuntimeError))
def test_impact_keeps_map_cycle_when_python_scan_fails(repository, monkeypatch, error):
    _, commit = repository
    old = commit({"a.py": "pass", "b.py": "pass"})
    new = commit({"a.py": "import b"})

    def ask(repo, data, identity, sha, questions, **kwargs):
        items = (QueryItem(paths=("m.ts", "n.ts", "m.ts")),) if sha == new else ()
        return tuple(QueryResult(state="found", items=items) for _ in questions)

    def expired(*args):
        raise error

    monkeypatch.setattr(impact, "_python_import_cycles", expired)
    result = check(repository, old, new, ask=ask)
    assert result.new_cycles == (("m.ts", "n.ts"),)
    assert "cycles_not_checked" in result.reasons


def test_python_module_suffix_index_preserves_resolution():
    files = impact._Files({"backend/pkg/x.py": "", "other/pkg/x.py": "", "src/y.py": ""})
    assert impact._target("py:pkg.x::run", "main.py", files) is None
    assert impact._target("py:y::run", "main.py", files) == ("src/y.py", "run")
    assert impact._target("py:.x::run", "backend/pkg/z.py", files) == ("backend/pkg/x.py", "run")
    rooted = impact._Files({**files, "pkg/x.py": ""})
    assert impact._target("py:pkg.x::run", "main.py", rooted) == ("pkg/x.py", "run")


def test_cycle_result_limit_is_stable_and_marks_incomplete():
    files = {
        f"{prefix}{number}.py": f"import {other}{number}"
        for number in range(101)
        for prefix, other in (("a", "b"), ("b", "a"))
    }
    first, complete = impact._python_import_cycles(impact._Files(), impact._Files(files), lambda: 10)
    second, other_complete = impact._python_import_cycles(
        impact._Files(), impact._Files(dict(reversed(tuple(files.items())))), lambda: 10
    )
    assert len(first) == 100
    assert first == second
    assert not complete and not other_complete


def test_new_edge_selects_shortest_of_multiple_return_paths():
    before = impact._Files({"a.py": "pass", "b.py": "import a\nimport c", "c.py": "import a"})
    after = impact._Files({**before, "a.py": "import b"})
    cycles, complete = impact._python_import_cycles(before, after, lambda: 10)
    assert cycles == {("a.py", "b.py")}
    assert complete


def test_unmapped_shell_change_marks_cycles_unchecked(repository):
    _, commit = repository
    old = commit({"task.sh": "echo old\n"})
    new = commit({"task.sh": "echo new\n"})
    result = check(repository, old, new)
    assert "cycles_not_checked" in result.reasons


def test_two_unreadable_revisions_are_not_mistaken_for_no_change(repository):
    repo, commit = repository
    (repo / "broken.py").write_bytes(bytes((255,)))
    old = commit({})
    (repo / "broken.py").write_bytes(bytes((254,)))
    new = commit({})
    result = check(repository, old, new)
    assert "cycles_not_checked" in result.reasons
    marker = impact._impact_tree(repo, new, lambda: 10)["broken.py"]
    assert marker.startswith("\0") and marker[1:] not in result.model_dump_json()


@pytest.mark.parametrize("failure", ("exception", "protocol"))
def test_failed_caller_query_does_not_hide_python_cycles(repository, failure):
    _, commit = repository
    old = commit({"lib.py": "def run(a): pass\n", "a.py": "pass\n", "b.py": "import a\n"})
    new = commit({"lib.py": "def run(a, b): pass\n", "a.py": "import b\n"})

    def fail(*args, **kwargs):
        if failure == "exception":
            raise RuntimeError("untrusted details")
        return ()

    result = check(repository, old, new, ask=fail)
    assert result.state == "not_checked" and result.code is None
    assert "internal_error" in result.reasons
    assert result.new_cycles == (("a.py", "b.py"),)
    assert "untrusted" not in result.model_dump_json()
