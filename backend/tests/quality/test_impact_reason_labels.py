"""Kiểm tra giao diện có từ ngữ cho mã kết quả ảnh hưởng."""

import ast
import re
from pathlib import Path


def test_frontend_labels_cover_backend_reason_codes():
    root = Path(__file__).resolve().parents[3]
    tree = ast.parse((root / "backend/aegisflow/quality/impact.py").read_text())
    codes: set[str] = set()

    def collect(node):
        codes.update(
            item.value
            for item in ast.walk(node)
            if isinstance(item, ast.Constant) and isinstance(item.value, str)
        )

    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in {"append", "add", "update"} and isinstance(node.func.value, ast.Name):
                if node.func.value.id in {"unknown", "reasons"}:
                    collect(node)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id == "_Issue":
                for keyword in node.keywords:
                    if keyword.arg == "code":
                        collect(keyword.value)
            if node.func.id == "note":
                if len(node.args) == 5:
                    collect(node.args[4])
                elif 2 <= len(node.args) <= 3:
                    collect(node.args[1])
        if isinstance(node, ast.Return) and isinstance(node.value, ast.Tuple) and len(node.value.elts) == 2:
            first, second = node.value.elts
            if isinstance(first, ast.Constant) and first.value in {"broken", "checked", "unknown"}:
                collect(second)
        if isinstance(node, ast.Assign):
            if any(isinstance(target, ast.Name) and target.id == "code" for target in node.targets):
                collect(node.value)
            if any(
                isinstance(target, ast.Tuple)
                and any(isinstance(item, ast.Name) and item.id == "reason" for item in target.elts)
                for target in node.targets
            ):
                collect(node.value)
    codes -= {
        "",
        "broken",
        "fixed",
        "checked",
        "unknown",
        "class",
        "decorator",
        "macro_invocation",
        "macro_definition",
        "attribute_item",
    }
    labels = (root / "web/src/features/runs/impact-reasons.ts").read_text()
    keys = set(re.findall(r"^  ([a-z_]+):", labels, re.MULTILINE))
    assert not (codes - keys), f"Missing impact reason labels: {sorted(codes - keys)}"
