"""Dựng Markdown từ câu trả lời đã kiểm quyền."""

import json
import re
from datetime import UTC, datetime
from urllib.parse import quote


def _text(value: object) -> str:
    text = " ".join(re.sub(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]", " ", str(value)).split())
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("@", "&#64;")
    text = re.sub(r"([\\`*_{}\[\]()#+.!|~=$^:-])", r"\\\1", text)
    return text


def _words(value: object) -> str:
    if isinstance(value, list):
        return ", ".join(_words(item) for item in value)
    if isinstance(value, dict):
        return " · ".join(f"{name}: {_words(item)}" for name, item in value.items())
    return str(value)


def _cell(value: object, vi: bool) -> str:
    """Cột chi phí và chi tiết là JSON dạng chuỗi: viết thành chữ, rỗng là chưa có số liệu."""
    if value == "too_few":
        return "Chưa đủ lượt" if vi else "Too few runs"
    if isinstance(value, str) and value[:1] in ("{", "["):
        try:
            value = _words(json.loads(value))
        except (ValueError, RecursionError):
            pass
    return _text(value) if value not in (None, "") else ("Chưa có số liệu" if vi else "No data")


def _link(label: str, route: str | None, origin: str) -> str:
    if not route:
        return _text(label)
    if (
        not route.startswith("/")
        or route.startswith("//")
        or "\\" in route
        or any(ord(c) < 32 for c in route)
    ):
        return _text(route)
    return f"[{_text(label)}]({origin.rstrip('/')}{quote(route, safe='/?:=&%~-._')})"


def render(question: dict, origin: str) -> str:
    """Chỉ tạo liên kết từ đường dẫn do server trả về."""
    answer = question["answer"]
    vi = question["language"] == "vi"
    unavailable = "Nguồn không còn" if vi else "Source no longer available"
    parts = ["# " + _text(question["text"])]
    as_of = answer["asOf"]
    if as_of is not None:
        if isinstance(as_of, str):
            as_of = datetime.fromisoformat(as_of.replace("Z", "+00:00"))
        stamp = as_of.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
        parts.append(("Số liệu lúc: " if vi else "Figures as of: ") + stamp)
    for block in answer["blocks"]:
        kind = block["kind"]
        if kind in ("finding", "maybe"):
            prefix = ("Có thể do: " if vi else "Possible cause: ") if kind == "maybe" else ""
            marks = "".join(f"[{i + 1}]" for i in block["sources"])
            parts.append(prefix + _text(block["text"]) + (" " + marks if marks else ""))
        elif kind == "table":
            index = block["result"]
            if index < 0 or index >= len(answer["results"]):
                continue
            result = answer["results"][index]
            if block["title"]:
                parts.append(_text(block["title"]))
            shown = [i for i, name in enumerate(result["labels"]) if name is not None]
            columns = [result["labels"][i] for i in shown]
            if columns:
                rows = [
                    "| " + " | ".join(_text(c) for c in columns) + " |",
                    "| " + " | ".join("---" for _ in columns) + " |",
                ]
                rows.extend(
                    "| " + " | ".join(_cell(row[i], vi) for i in shown) + " |" for row in result["rows"][:20]
                )
                parts.append("\n".join(rows))
            if result["more"] or len(result["rows"]) > 20:
                parts.append("Chỉ 20 dòng đầu" if vi else "Only the first 20 rows")
        elif kind == "draft":
            text = block["text"]
            if block["reason"] is not None:
                parts.append("Bản soạn đã bị giữ lại" if vi else "The draft was withheld")
                continue
            longest = max((len(m.group()) for m in re.finditer(r"`+", text)), default=0)
            fence = "`" * max(3, longest + 1)
            parts.append(f"{fence}\n{text}\n{fence}")
        elif kind == "open":
            parts.append(_link("Mở" if vi else "Open", block["route"], origin))
    if answer["noSource"]:
        parts.append("Không có nguồn" if vi else "No source")
    if answer["sources"]:
        parts.append("## " + ("Nguồn" if vi else "Sources"))
        parts.append(
            "\n".join(
                f"{i}. "
                + (_link(source["title"], source["route"], origin) if source["title"] else unavailable)
                for i, source in enumerate(answer["sources"], 1)
            )
        )
    return "\n\n".join(parts) + "\n"
