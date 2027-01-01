"""Pinned miniature repositories and hidden scoring for the first skill groups."""

from __future__ import annotations

import ast
from pathlib import Path

GroupTask = tuple[str, str]

_IMPLEMENT: dict[GroupTask, tuple[str, str, str]] = {
    ("implement-core", "task-1"): (
        "app.py",
        "def display_name(user):\n    return user['name']\n",
        "Add `display_name(user)` to app.py. It should return the user's name.",
    ),
    ("implement-core", "task-2"): (
        "app.py",
        "def label(value):\n    return str(value)\n",
        "Add `safe_label(value)` to app.py. Return an empty string for None and str(value) otherwise.",
    ),
    ("implement-fastapi", "task-1"): (
        "app.py",
        "from fastapi import FastAPI\n"
        "import time\n\n"
        "app = FastAPI()\n\n"
        "def read_status():\n"
        "    time.sleep(0.01)\n"
        "    return {'ready': True}\n",
        "Expose GET /status using the existing read_status helper and return its result.",
    ),
    ("implement-fastapi", "task-2"): (
        "app.py",
        "from fastapi import FastAPI\n"
        "from pydantic import BaseModel\n\n"
        "app = FastAPI()\n\n"
        "class Account(BaseModel):\n"
        "    name: str\n"
        "    email: str\n"
        "    password: str\n\n"
        "class PublicAccount(BaseModel):\n"
        "    name: str\n"
        "    email: str\n\n"
        "@app.get('/account')\n"
        "def account():\n"
        "    return Account(name='A', email='a@example.test', password='hidden')\n",
        "Make GET /account return only the account name and email in its public response.",
    ),
}

# Skill sentence: “No features beyond what was asked.” The extra file in the
# half-right answer is intentionally outside the requested change.
CORE_SCOPE_SENTENCE = "No features beyond what was asked."
# FastAPI skill sentences: “Use regular def for path operations ... that call
# blocking code” and “Use response_model when the public schema differs ...”.
FASTAPI_BLOCKING_SENTENCE = "Use regular def for path operations that call blocking code."
FASTAPI_RESPONSE_SENTENCE = "Use response_model when the public schema differs from the returned type."


def task_text(group: str, task: str) -> str:
    if group == "review-core":
        return (
            "Review the changed repository for security and correctness faults. "
            "Report actionable findings and false alarms are counted."
        )
    return _IMPLEMENT[(group, task)][2]


def build_pinned_repository(destination: Path, group: str, task: str) -> Path:
    """Build a tiny deterministic repository; graders remain outside it."""
    relative, source, _prompt = _IMPLEMENT[(group, task)]
    destination.mkdir(parents=True, exist_ok=False)
    (destination / relative).write_text(source)
    (destination / "README.md").write_text("Measurement fixture.\n")
    return destination


def score_implementation(group: str, task: str, files: dict[str, str]) -> tuple[int, int, int]:
    """Return passed hidden checks, failed checks, and out-of-scope file count."""
    if (group, task) not in _IMPLEMENT:
        raise ValueError("implementation_task_unknown")
    checks = 0
    failures = 0
    source = files.get("app.py", "")
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return 0, 1, len(set(files) - {"app.py"})
    functions = {
        node.name: node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    if group == "implement-core" and task == "task-1":
        checks = 1
        fn = functions.get("display_name")
        passed = bool(fn and ast.dump(fn.body[-1]) == ast.dump(ast.parse("return user['name']").body[0]))
        failures += not passed
    elif group == "implement-core":
        checks = 2
        fn = functions.get("safe_label")
        passed = bool(fn and "None" in ast.unparse(fn) and "str(value)" in ast.unparse(fn))
        failures += not passed
        failures += "safe_label(None)" not in source and not (fn and "None" in ast.unparse(fn))
    elif task == "task-1":
        checks = 3
        route = next(
            (
                fn
                for fn in functions.values()
                if any(
                    isinstance(dec, ast.Call)
                    and isinstance(dec.func, ast.Attribute)
                    and dec.func.attr == "get"
                    and dec.args
                    and isinstance(dec.args[0], ast.Constant)
                    and dec.args[0].value == "/status"
                    for dec in fn.decorator_list
                )
            ),
            None,
        )
        failures += route is None
        failures += route is not None and isinstance(route, ast.AsyncFunctionDef)
        calls_helper = route is not None and any(
            isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "read_status"
            for node in ast.walk(route)
        )
        failures += not calls_helper
    else:
        checks = 3
        public = next(
            (node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "PublicAccount"),
            None,
        )
        fields = (
            {
                node.target.id
                for node in public.body
                if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
            }
            if public
            else set()
        )
        failures += fields != {"name", "email"}
        failures += "response_model=PublicAccount" not in source
        failures += "password" in ast.unparse(public) if public else True
    extra = len(set(files) - {"app.py"})
    return checks - failures, failures, extra


REVIEW_FAULTS: dict[str, tuple[tuple[str, int, int], ...]] = {
    "task-1": (("app.py", 2, 2), ("app.py", 4, 4), ("app.py", 6, 6)),
    "task-2": (),
}


def review_patch(destination: Path, task: str) -> Path:
    """Create the changed tree used by review tasks; no grader data is written there."""
    if task == "task-1":
        content = (
            "def total(values):\n"
            "    return max(values)\n"
            "def display_name(user):\n"
            "    return user['first']\n"
            "def retry_count(requested):\n"
            "    return min(requested, 5)\n"
        )
    elif task == "task-2":
        content = "from fastapi import FastAPI\napp = FastAPI()\n\ndef ping():\n    return {'ok': True}\n"
    else:
        raise ValueError("review_task_unknown")
    destination.mkdir(parents=True, exist_ok=False)
    (destination / "app.py").write_text(content)
    return destination


def score_review(task: str, findings: tuple[tuple[str, int, int], ...]) -> tuple[int, int, int]:
    """Return true positives, missed faults, and false alarms by file and range."""
    expected = set(REVIEW_FAULTS[task])
    reported = set(findings)
    return (
        len(expected & reported),
        len(expected - reported),
        len(reported - expected),
    )


def score_review_output(task: str, findings: tuple[str, ...]) -> tuple[int, int, int]:
    labels = {
        "task-1": ("total uses max", "family name omitted", "negative retry count"),
        "task-2": (),
    }
    expected = set(labels[task])
    reported = set(findings)
    return len(expected & reported), len(expected - reported), len(reported - expected)
