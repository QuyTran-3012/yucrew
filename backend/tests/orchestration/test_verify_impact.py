"""Đường verify dùng image graph và hỏi map mà không chờ nền."""

from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any, cast

import pytest

from aegisflow.contracts.impact import ImpactCounts, ImpactResult
from aegisflow.execution import impact_check as module
from aegisflow.execution.impact_check import VerifyImpact
from aegisflow.runtime.code_graph import QueryItem, QueryResult
from aegisflow.settings import Settings


def checker(tmp_path, binding=None):
    conn = SimpleNamespace(execute=lambda stmt: SimpleNamespace(first=lambda: binding))
    settings = Settings(database_url="postgresql://localhost/aegisflow_test", data_dir=tmp_path)
    stage = SimpleNamespace(project_id="project", task_key="TASK-1")
    plan = SimpleNamespace(tasks=(SimpleNamespace(key="TASK-1", allowed_files=("lib.py",)),))
    return VerifyImpact(
        cast(Any, SimpleNamespace(connect=lambda: nullcontext(conn))),
        settings,
        cast(Any, stage),
        cast(Any, plan),
        tmp_path,
        "impact-tests",
        lambda: False,
    )


def test_no_image_keeps_python_and_reports_all_other_parsers(tmp_path, monkeypatch):
    check = checker(tmp_path)
    monkeypatch.setattr(
        module, "image_digest", lambda image: (_ for _ in ()).throw(module.GraphError("image_unavailable"))
    )

    def inspect(*args, **kwargs):
        from aegisflow.quality.impact import compare_interfaces

        before = {
            "lib.py": "def run(a): pass\n",
            "lib.ts": "export function f(a) {}",
            "lib.js": "export function f(a) {}",
            "lib.rs": "pub fn f() {}",
            "lib.vue": "<script>export function f(a) {}</script>",
        }
        delta = compare_interfaces(before, {p: "" for p in before}, syntax_parser=kwargs["syntax_parser"])
        assert [c.before.path for c in delta.changes] == ["lib.py"]
        assert {i.path for i in delta.not_checked if i.code == "parser_unavailable"} == set(before) - {
            "lib.py"
        }
        assert kwargs["allowed_files"] == ("lib.py",)
        assert kwargs["defer_cycles"] is True
        return ImpactResult(state="not_checked", mode="without_map", counts=ImpactCounts(not_checked=4))

    monkeypatch.setattr(module, "check_impact", inspect)
    assert check("a" * 40, "b" * 40).state == "not_checked"


def test_parser_uses_graphcycle_resolution_and_remaining_budget(tmp_path, monkeypatch):
    check = checker(tmp_path)
    image = "sha256:" + "a" * 64
    check.settings = check.settings.model_copy(update={"graph_image": image})
    seen = []
    monkeypatch.setattr(module, "image_digest", lambda value: seen.append(value) or image)

    def parse(sources, **kwargs):
        assert kwargs["image"] == image
        assert 0 < kwargs["deadline_s"] <= 60
        assert kwargs["install"] == "impact-tests"
        return (None,) * len(sources)

    monkeypatch.setattr(module, "parse_sources", parse)

    def inspect(*args, **kwargs):
        parser = kwargs["syntax_parser"]
        assert parser((("typescript", b"export {}"),)) == (None,)
        assert parser((("rust", b"pub fn f() {}"),)) == (None,)
        return ImpactResult(state="not_checked", mode="without_map", counts=ImpactCounts(not_checked=2))

    monkeypatch.setattr(module, "check_impact", inspect)
    check("a" * 40, "b" * 40)
    assert seen == [image]


@pytest.mark.parametrize("ready", [True, False])
def test_cycles_asked_at_end_compare_before_and_after_without_wait(tmp_path, monkeypatch, ready):
    check = checker(tmp_path, SimpleNamespace(id="repo", code_map=True))
    check.repository, check.before, check.after = "repo", "a" * 40, "b" * 40
    result = ImpactResult(
        state="not_checked",
        mode="without_map",
        counts=ImpactCounts(not_checked=1),
        reasons=("cycles_not_checked",),
    )
    monkeypatch.setattr(module, "state", lambda *a: {"state": "ready" if ready else "building"})
    asked = []

    def query(repo, data, identity, commit, questions, **kwargs):
        assert identity == "7:projectrepo" and questions == (("cycles", None),)
        asked.append(commit)
        old = QueryItem(paths=("a.py", "b.py", "a.py"))
        new = QueryItem(paths=("c.py", "d.py", "c.py"))
        return (QueryResult(state="found", items=(old,) if commit == check.before else (old, new)),)

    monkeypatch.setattr(module, "query_many", query)
    monkeypatch.setattr("aegisflow.quality.impact._impact_tree", lambda *args: {})
    final = check.finish(result)
    if ready:
        assert asked == [check.before, check.after]
        assert final.new_cycles == (("c.py", "d.py"),)
        assert final.state == "ok" and not final.reasons
    else:
        assert not asked and final.reasons == ()
        assert final.new_cycles == ()


def test_finish_deadline_keeps_broken_evidence_without_failing(tmp_path):
    check = checker(tmp_path)
    check.before, check.after, check.budget = "a" * 40, "b" * 40, 0
    result = ImpactResult(
        state="broken",
        mode="without_map",
        counts=ImpactCounts(broken=1, not_checked=1),
        reasons=("cycles_not_checked",),
        code="impact_unresolved",
    )
    final = check.finish(result)
    assert final.code is None and final.state == "not_checked"
    assert "deadline" in final.reasons and final.counts.broken == 1


def test_binding_failure_still_runs_plain_search(tmp_path, monkeypatch):
    check = checker(tmp_path)

    def unavailable():
        raise OSError("unavailable")

    check.engine = cast(Any, SimpleNamespace(connect=unavailable))
    seen = []

    def inspect(*args, **kwargs):
        seen.append(args)
        assert kwargs["ask"](*args[:3], "a" * 40, (("callers", "run"),))[0].state == "failed"
        return ImpactResult(state="ok", mode="without_map", counts=ImpactCounts())

    monkeypatch.setattr(module, "check_impact", inspect)
    assert check("a" * 40, "b" * 40).mode == "without_map"
    assert len(seen) == 1


@pytest.mark.parametrize("task_key, files", [("TASK-1", ("lib.py",)), (None, ("lib.py", "other.py"))])
def test_only_the_files_of_the_verified_scope_may_be_repaired(tmp_path, monkeypatch, task_key, files):
    check = checker(tmp_path)
    check.input = cast(Any, SimpleNamespace(project_id="project", task_key=task_key))
    check.plan = cast(
        Any,
        SimpleNamespace(
            tasks=(
                SimpleNamespace(key="TASK-1", allowed_files=("lib.py",)),
                SimpleNamespace(key="TASK-2", allowed_files=("other.py",)),
            )
        ),
    )
    seen = []

    def inspect(*args, **kwargs):
        seen.append(kwargs["allowed_files"])
        return ImpactResult(state="ok", mode="without_map", counts=ImpactCounts())

    monkeypatch.setattr(module, "check_impact", inspect)
    check("a" * 40, "b" * 40)
    assert seen == [files]


@pytest.mark.parametrize("on", [True, False])
def test_repository_switch_decides_whether_the_map_is_asked(tmp_path, monkeypatch, on):
    check = checker(tmp_path, SimpleNamespace(id="repo", code_map=on))
    monkeypatch.setattr(module, "state", lambda *a: {"state": "ready"})
    asked = []
    monkeypatch.setattr(
        module, "query_many", lambda *a, **k: asked.append(a) or (QueryResult(state="none_found"),)
    )

    def inspect(*args, ask, **kwargs):
        answer = ask(tmp_path, tmp_path, "identity", "a" * 40, (("callers", "run"),))
        assert answer[0].state == ("none_found" if on else "failed")
        return ImpactResult(state="ok", mode="map", counts=ImpactCounts())

    monkeypatch.setattr(module, "check_impact", inspect)
    check("a" * 40, "b" * 40)
    assert bool(asked) is on


def test_finish_keeps_partial_cycles_when_deadline_expires(tmp_path, monkeypatch):
    check = checker(tmp_path, SimpleNamespace(id="repo", code_map=True))
    check.repository, check.before, check.after = "repo", "a" * 40, "b" * 40
    check.budget = 0
    result = ImpactResult(
        state="not_checked",
        mode="without_map",
        counts=ImpactCounts(not_checked=1),
        reasons=("cycles_not_checked",),
        new_cycles=(("old.py", "prior.py"),),
    )
    monkeypatch.setattr(module, "compare_import_cycles", lambda *args, **kwargs: ((("a.py", "b.py"),), False))
    final = check.finish(result)
    assert final.new_cycles == (("a.py", "b.py"), ("old.py", "prior.py"))
    assert "deadline" in final.reasons
    assert "cycles_not_checked" in final.reasons
