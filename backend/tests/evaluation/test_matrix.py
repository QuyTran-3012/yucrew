import ast
import re
from pathlib import Path

import pytest
import yaml

from aegisflow.evaluation.release import load_matrix

ROOT = Path(__file__).resolve().parents[3]
MATRIX = ROOT / "evals/release/matrix.yaml"


def _unconditional_skip(decorators):
    for decorator in decorators:
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        if not isinstance(target, ast.Attribute) or target.attr not in {"skip", "skipif", "xfail"}:
            continue
        if target.attr == "skip" or not isinstance(decorator, ast.Call):
            return True
        condition = (
            decorator.args[0]
            if decorator.args
            else next((k.value for k in decorator.keywords if k.arg == "condition"), None)
        )
        if condition is None:
            return target.attr == "xfail"
        if isinstance(condition, ast.Constant) and condition.value is True:
            return True
    return False


def _check_vitest_source(source, title):
    names = title.split(" > ")
    for index, name in enumerate(names):
        kind = "describe" if index < len(names) - 1 else "(?:it|test)"
        assert re.search(r"\b" + kind + r"\(\s*([\"'`])" + re.escape(name) + r"\1", source)
    assert not re.search(r"\b(?:describe|it|test)\.(?:skip|todo|fails)\b", source)


def _check_refs(path):
    matrix = load_matrix(path)
    for entry in matrix.entries:
        for claim in entry.claims:
            for ref in claim.tests:
                if ref.suite == "pytest":
                    parts = ref.id.split("::")
                    assert len(parts) >= 2 and parts[0].startswith("backend/tests/")
                    source = ROOT / parts[0]
                    assert source.is_file() and source.resolve().is_relative_to(ROOT / "backend/tests")
                    tree = ast.parse(source.read_text(encoding="utf-8"))
                    nodes = tree.body
                    for assignment in nodes:
                        if isinstance(assignment, (ast.Assign, ast.AnnAssign)) and any(
                            isinstance(n, ast.Name) and n.id == "pytestmark" for n in ast.walk(assignment)
                        ):
                            value = assignment.value
                            if value is not None:
                                marks = value.elts if isinstance(value, (ast.List, ast.Tuple)) else [value]
                                assert not _unconditional_skip(marks)
                    node: ast.AST = tree
                    for name in parts[1:]:
                        matches = [
                            n
                            for n in nodes
                            if isinstance(n, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                            and n.name == name
                        ]
                        assert len(matches) == 1
                        node = matches[0]
                        assert not _unconditional_skip(node.decorator_list)
                        nodes = node.body
                    assert isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(
                        "test_"
                    )
                    assert not any(
                        isinstance(stmt, ast.Expr)
                        and isinstance(stmt.value, ast.Call)
                        and isinstance(stmt.value.func, ast.Attribute)
                        and isinstance(stmt.value.func.value, ast.Name)
                        and stmt.value.func.value.id == "pytest"
                        and stmt.value.func.attr in {"skip", "xfail"}
                        for stmt in node.body
                    )
                elif ref.suite == "playwright":
                    pattern = re.compile(r'\btest(?:\.only)?\(\s*(["\'`])' + re.escape(ref.id) + r"\1")
                    sources = [p.read_text(encoding="utf-8") for p in (ROOT / "web").rglob("*.spec.ts")]
                    assert any(pattern.search(source) for source in sources)
                    disabled = re.compile(
                        r'\btest\.(?:skip|fixme|fail)\(\s*(["\'`])' + re.escape(ref.id) + r"\1"
                    )
                    assert not any(disabled.search(source) for source in sources)
                elif ref.suite == "vitest":
                    filename, title = ref.id.split("::", 1)
                    source = ROOT / "web" / filename
                    assert source.is_file() and source.resolve().is_relative_to(ROOT / "web/src")
                    assert source.name.endswith((".test.ts", ".test.tsx"))
                    _check_vitest_source(source.read_text(encoding="utf-8"), title)
                else:
                    pytest.fail("unknown suite")


def test_matrix_references_exist_and_are_not_unconditionally_disabled():
    _check_refs(MATRIX)


def test_renamed_reference_is_rejected(tmp_path):
    data = yaml.safe_load(MATRIX.read_text(encoding="utf-8"))
    ref = next(ref for entry in data["entries"] for claim in entry["claims"] for ref in claim["tests"])
    ref["id"] += "_renamed_missing"
    copy = tmp_path / "matrix.yaml"
    copy.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(AssertionError):
        _check_refs(copy)


def test_unconditional_skip_and_xfail_are_detected():
    for source in (
        '@pytest.mark.skip(reason="x")\ndef test_x(): pass',
        "@pytest.mark.xfail\ndef test_x(): pass",
        '@pytest.mark.skipif(True, reason="x")\ndef test_x(): pass',
    ):
        function = ast.parse(source).body[0]
        assert isinstance(function, ast.FunctionDef)
        assert _unconditional_skip(function.decorator_list)
    function = ast.parse("@pytest.mark.xfail(False)\ndef test_x(): pass").body[0]
    assert isinstance(function, ast.FunctionDef)
    assert not _unconditional_skip(function.decorator_list)


def test_every_spec_row_has_atomic_claims_and_auditable_gaps():
    matrix = load_matrix(MATRIX)
    assert {entry.code for entry in matrix.entries} == {
        *(f"P0-{n}" for n in range(1, 5)),
        *(f"P1-{n}" for n in range(1, 10)),
    }
    for entry in matrix.entries:
        assert len(entry.claims) >= 3, entry.code
        for claim in entry.claims:
            assert "Chưa điền" not in claim.claim
            assert len(claim.tests) <= 3
            if not claim.tests:
                reason = claim.open_reason
                assert reason is not None
                assert "đã tìm:" in reason and "gần nhất:" in reason, (entry.code, claim.claim)
                assert re.search(r"backend/tests/[\w/]+\.py::test_\w+", reason)
                assert "không thấy code" in reason or re.search(
                    r"có code, thiếu test: backend/aegisflow/[\w/]+\.py:\d+", reason
                )


def test_vitest_reference_uses_the_recorded_junit_name(tmp_path):
    data = yaml.safe_load(MATRIX.read_text(encoding="utf-8"))
    ref = data["entries"][0]["claims"][0]["tests"][0]
    ref.update(
        suite="vitest",
        id="src/lib/api/event-stream.test.ts::event stream > "
        "reloads the snapshot on resync and reopens from its streamSeq",
    )
    copy = tmp_path / "matrix.yaml"
    copy.write_text(yaml.safe_dump(data), encoding="utf-8")
    _check_refs(copy)
    ref["id"] += "_renamed_missing"
    copy.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(AssertionError):
        _check_refs(copy)


@pytest.mark.parametrize("mark", ["skip", "todo", "fails"])
def test_disabled_vitest_group_or_case_is_rejected(mark):
    source = 'describe("group", () => { it("case", () => { expect(true).toBe(true); }); });'
    _check_vitest_source(source, "group > case")
    for kind in ("describe", "it"):
        with pytest.raises(AssertionError):
            _check_vitest_source(source.replace(kind + "(", kind + "." + mark + "("), "group > case")
