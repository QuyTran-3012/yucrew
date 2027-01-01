"""Cầu nối grammar đã ghim; không import hoặc thực thi mã được phân tích."""

import importlib
import importlib.metadata
import json
import re
import sys
from bisect import bisect_left


def parse(language, source):
    grammar = "typescript" if language in {"typescript", "tsx"} else language
    versions = {"typescript": "0.23.2", "javascript": "0.25.0", "rust": "0.24.2"}
    if grammar not in versions:
        raise ValueError("parser_unavailable")
    if len(source.encode()) > 1024 * 1024:
        raise ValueError("parser_limit")
    if importlib.metadata.version("tree-sitter") != "0.25.2" or (
        importlib.metadata.version("tree-sitter-" + grammar) != versions[grammar]
    ):
        raise ValueError("parser_version")
    binding = importlib.import_module("tree_sitter")
    module = importlib.import_module("tree_sitter_" + grammar)
    factory = getattr(module, "language_" + language if grammar == "typescript" else "language")
    raw = source.encode()
    parser = binding.Parser(binding.Language(factory()))
    root = parser.parse(raw).root_node
    spans = []
    if language in {"typescript", "tsx"}:
        # Grammar chưa đọc import type; giữ byte/dòng và đánh dấu khai báo chứa nó.
        pattern = (
            rb"\bimport\s*\(\s*(?:\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*')"
            rb"\s*\)\s*(?:\.\s*[A-Za-z_$][A-Za-z0-9_$]*)+"
        )

        def replace(match):
            token = root.descendant_for_byte_range(match.start(), match.start() + 1)
            if token.type != "import":
                return match.group()
            spans.append((match.start(), match.end()))
            return b"_" + bytes(c if c in {10, 13} else 32 for c in match.group()[1:])

        raw = re.sub(pattern, replace, raw)
    if spans:
        root = parser.parse(raw).root_node
    starts = tuple(start for start, _ in spans)
    count = 0

    def pack(node, field=None, depth=0):
        nonlocal count
        count += 1
        if count > 250000 or depth > 100:
            raise ValueError("parser_limit")
        children = [pack(c, node.field_name_for_child(i), depth + 1) for i, c in enumerate(node.children)]
        index = bisect_left(starts, node.end_byte) - 1
        packed = {
            "kind": node.type,
            "text": None if children else node.text.decode(),
            "line": node.start_point.row + 1,
        }
        if field is not None:
            packed["field"] = field
        if node.has_error or (index >= 0 and spans[index][1] > node.start_byte):
            packed["error"] = True
        if children:
            packed["children"] = children
        return packed

    return pack(root)


def main() -> None:
    limit = 64 * 1024 * 1024
    raw = sys.stdin.buffer.read(16 * 1024 * 1024 + 1)
    if len(raw) > 16 * 1024 * 1024:
        raise ValueError("parser_limit")
    sources = json.loads(raw)
    if len(sources) > 512 or sum(len(s.encode()) for _, s in sources) > 8 * 1024 * 1024:
        raise ValueError("parser_limit")
    output = []
    used = 2
    for language, source in sources:
        try:
            encoded = json.dumps(parse(language, source), ensure_ascii=False, separators=(",", ":")).encode()
            if used + len(encoded) > limit - 4096:
                encoded = b'{"kind":"program","text":null,"line":1,"failure":"parser_limit"}'
        except ValueError as exc:
            code = str(exc)
            encoded = (
                json.dumps({"kind": "program", "text": None, "line": 1, "failure": code}).encode()
                if code in {"parser_limit", "parser_version"}
                else b"null"
            )
        except Exception:
            encoded = b"null"
        output.append(encoded)
        used += len(encoded) + 1
    sys.stdout.buffer.write(b"[" + b",".join(output) + b"]")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # Không đưa ngoại lệ chứa nội dung nguồn ra stdout/stderr.
        sys.exit(1)
