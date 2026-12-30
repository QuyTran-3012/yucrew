"""Chữ của một mục thư viện như agent đọc: gọn, có mã để trích dẫn, không kèm nguồn hay mã băm."""

import json

from aegisflow.contracts.library import LibraryKind


def render(id: str, kind: LibraryKind, content: str, level: str | None = None) -> str:
    if kind == "rule":
        title, _, body = content.strip().partition("\n")
        mark = " (advisory)" if level == "advisory" else ""
        return f"### {id}{mark}: {title.removeprefix('### ')}\n{body.strip()}"
    if kind == "check":
        item = json.loads(content)
        rules = ", ".join(item["rule_ids"])
        line = f"- {id} ({item['mode']}): {item['tool']} {item['tool_version']}"
        return f"{line}; {rules}" if rules else line
    if kind == "file_template":
        item = json.loads(content)
        names = ", ".join(item["placeholders"])
        return f"## {id}: {item['path_pattern']}\nPlaceholders: {names}\n{item['content'].strip()}"
    return f"## {id}\n{content.strip()}"
