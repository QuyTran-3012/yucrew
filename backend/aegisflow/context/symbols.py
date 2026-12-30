"""Trích xuất tên được khai báo từ mã nguồn."""

import ast
import re


def _strip_literals(text: str) -> str:
    pattern = (
        r"/\*[\s\S]*?\*/|//[^\n]*|\x60(?:\\[\s\S]|[^\x60\\])*\x60|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'"
    )
    return re.sub(pattern, lambda m: "".join("\n" if c == "\n" else " " for c in m.group()), text)


def extract_symbols(path: str, text: str) -> tuple[str, ...]:
    found: set[str] = set()
    if path.endswith(".py"):
        try:
            module = ast.parse(text)
            for node in module.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    found.add(node.name)
                    if isinstance(node, ast.ClassDef):
                        found.update(
                            f"{node.name}.{method.name}"
                            for method in node.body
                            if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef))
                            and not method.name.startswith("_")
                        )
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            return ()
    elif path.endswith((".ts", ".tsx", ".js", ".jsx", ".mjs")):
        text = _strip_literals(text)
        for line in text.splitlines():
            match = re.match(
                r"^\s*export\s+(?:default\s+)?(?:(?:declare|abstract|async)\s+)*(?:function|class|const|let|var|interface|type|enum)\s+([\w$]+)",
                line,
            )
            if match:
                found.add(match.group(1))
            elif re.match(r"^\s*export\s+default\b", line):
                found.add("default")
            match = re.match(r"^\s*export\s+\*\s+as\s+([\w$]+)", line)
            if match:
                found.add(match.group(1))
        # Khối `export { ... }` thường trải nhiều dòng.
        for block in re.findall(r"^[ \t]*export\s+(?:type\s+)?\{([^}]*)\}", text, re.M):
            for item in block.split(","):
                name = item.strip().split()[-1:]
                if name and re.fullmatch(r"[\w$]+", name[0]):
                    found.add(name[0])
    return tuple(sorted(found)[:200])
