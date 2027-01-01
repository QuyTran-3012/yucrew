"""Hai đề ghim và đối chứng kín, không đưa bộ kiểm vào cây làm việc."""

import shutil
import subprocess
import sys
from pathlib import Path

from aegisflow.evaluation.code_map_trial import Task


def task_text(task: Task) -> str:
    if task == "task-1":
        return (
            "Make bound_locks accept its existing conn argument as keyword-only. "
            "Update all production callers, preserving lock order and timeout behavior. "
            "Acceptance: no production positional calls remain; existing locking behavior is unchanged."
        )
    return (
        "Rename installedVersion to detectedVersion for runtime CLI profiles end to end, "
        "including API serialization, generated API schema/types, fixtures and the runtime page. "
        "Keep the unrelated agent registry version field unchanged. "
        "Acceptance: the runtime page reads detectedVersion and missing data keeps its current label."
    )


def replacements(path: str, text: str, task: Task) -> str:
    if task == "task-1":
        if path == "backend/aegisflow/db/engine.py":
            return text.replace("def bound_locks(conn:", "def bound_locks(*, conn:")
        return text.replace("bound_locks(conn)", "bound_locks(conn=conn)")
    # Giữ trường của registry độc lập; chỉ đổi miền runtime.
    if path == "backend/aegisflow/api/runtime_views.py" or path.startswith("web/src/features/runtime/"):
        return text.replace("installedVersion", "detectedVersion")
    if path == "web/src/lib/fixture/fixture-client.ts":
        return text.replace('installedVersion: "2.1.333"', 'detectedVersion: "2.1.333"').replace(
            "installedVersion: null", "detectedVersion: null"
        )
    if path == "web/src/generated/api.ts":
        start = text.index("        ProfileView:")
        end = text.index("\n        };", start)
        return text[:start] + text[start:end].replace("installedVersion", "detectedVersion") + text[end:]
    if path == "contracts/openapi.json":
        import json

        obj = json.loads(text)
        profile = obj["components"]["schemas"]["ProfileView"]
        if "installedVersion" in profile["properties"]:
            profile["properties"]["detectedVersion"] = profile["properties"].pop("installedVersion")
            profile["required"] = [
                "detectedVersion" if k == "installedVersion" else k for k in profile["required"]
            ]
        return json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    return text


def targets(repository: Path, task: Task) -> tuple[Path, ...]:
    if task == "task-1":
        return tuple(sorted((repository / "backend/aegisflow").rglob("*.py")))
    return (
        repository / "backend/aegisflow/api/runtime_views.py",
        repository / "contracts/openapi.json",
        repository / "web/src/generated/api.ts",
        repository / "web/src/lib/fixture/fixture-client.ts",
        *sorted((repository / "web/src/features/runtime").glob("*")),
    )


def patch(repository: Path, task: Task, *, complete: bool) -> None:
    selected = targets(repository, task)
    if not complete:
        selected = (
            repository
            / (
                "backend/aegisflow/db/engine.py"
                if task == "task-1"
                else "backend/aegisflow/api/runtime_views.py"
            ),
        )
    for path in selected:
        if path.is_file():
            before = path.read_text()
            after = replacements(path.relative_to(repository).as_posix(), before, task)
            if before != after:
                path.write_text(after)


HIDDEN = r"""
import ast, json, pathlib, sys
root = pathlib.Path(sys.argv[1])
if sys.argv[2] == "task-1":
    engine = root / "backend/aegisflow/db/engine.py"
    tree = ast.parse(engine.read_text())
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "bound_locks")
    assert not fn.args.args and [a.arg for a in fn.args.kwonlyargs] == ["conn"]
    assert fn.args.kw_defaults == [None]
    body = fn.body
    if (body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)):
        body = body[1:]
    expected = ast.parse('conn.execute(text("SET LOCAL lock_timeout = \'2s\'"))').body
    # Đối chiếu thân hàm giữ nguyên; không thực thi mã do CLI viết trên host.
    assert ast.dump(ast.Module(body=body, type_ignores=[])) == ast.dump(
        ast.Module(body=expected, type_ignores=[]))
    callers = set()
    for path in (root / "backend/aegisflow").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "bound_locks"):
                assert not node.args and [k.arg for k in node.keywords] == ["conn"], path.relative_to(root)
                callers.add(path.relative_to(root).as_posix())
    assert len(callers) >= 3
else:
    path = root / "backend/aegisflow/api/runtime_views.py"
    tree = ast.parse(path.read_text())
    profile = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "ProfileView")
    fields = {n.target.id for n in profile.body if isinstance(n, ast.AnnAssign)}
    assert "detectedVersion" in fields and "installedVersion" not in fields
    constructors = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
                    and isinstance(n.func, ast.Name) and n.func.id == "ProfileView"]
    assert constructors and all("detectedVersion" in {k.arg for k in n.keywords} for n in constructors)
    schema = json.loads((root / "contracts/openapi.json").read_text())["components"]["schemas"]["ProfileView"]
    assert "detectedVersion" in schema["properties"] and "detectedVersion" in schema["required"]
    assert "installedVersion" not in schema["properties"]
    api = (root / "web/src/generated/api.ts").read_text()
    api = api.split("        ProfileView:", 1)[1].split("\n        };", 1)[0]
    assert "detectedVersion" in api and "installedVersion" not in api
    page = (root / "web/src/features/runtime/runtime.tsx").read_text()
    assert "p.detectedVersion" in page and "p.installedVersion" not in page
    assert 't("runtime.noData")' in page
    fixture = (root / "web/src/lib/fixture/fixture-client.ts").read_text()
    assert "detectedVersion:" in fixture
    registry = (root / "backend/aegisflow/api/agent_registry.py").read_text()
    assert "installedVersion:" in registry
"""


def hidden_check(repository: Path, task: Task, destination: Path) -> bool:
    if destination.exists() or destination.resolve().is_relative_to(repository.resolve()):
        raise ValueError("hidden_destination_invalid")
    shutil.copytree(repository, destination, ignore=shutil.ignore_patterns(".git"))
    script = destination / "measure-hidden-check.py"
    script.write_text(HIDDEN)
    result = subprocess.run(
        (sys.executable, "-I", str(script), str(destination), task), capture_output=True, timeout=60
    )
    return result.returncode == 0
