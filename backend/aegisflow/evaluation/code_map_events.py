"""Đếm sự kiện CLI mà không lưu nội dung công cụ."""

import json
from collections.abc import Iterable
from typing import Any

from aegisflow.contracts.base import Contract, Counter


class EventCounts(Contract):
    files_read: Counter
    searches: Counter
    code_map_calls: Counter
    malformed: Counter


def count_events(lines: Iterable[str]) -> EventCounts:
    paths: set[str] = set()
    searches = 0
    calls = 0
    malformed = 0
    seen: set[str] = set()
    for line in lines:
        try:
            event = json.loads(line)
            if not isinstance(event, dict):
                raise ValueError
        except (ValueError, TypeError):
            malformed += 1
            continue
        blocks: list[dict[str, Any]] = []
        message = event.get("message")
        if event.get("type") == "assistant" and isinstance(message, dict):
            content = message.get("content")
            if isinstance(content, list):
                blocks.extend(
                    part for part in content if isinstance(part, dict) and part.get("type") == "tool_use"
                )
        item = event.get("item")
        if (
            event.get("type") == "item.completed"
            and isinstance(item, dict)
            and item.get("type") == "mcp_tool_call"
        ):
            blocks.append(item)
        for block in blocks:
            identifier = block.get("id")
            if isinstance(identifier, str):
                if identifier in seen:
                    continue
                seen.add(identifier)
            name = block.get("name", block.get("tool"))
            if not isinstance(name, str):
                malformed += 1
                continue
            name = name.removeprefix("mcp__broker__")
            arguments = block.get("input", block.get("arguments"))
            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments)
                except ValueError:
                    arguments = None
            if not isinstance(arguments, dict):
                malformed += 1
                continue
            if name == "read_file":
                path = arguments.get("path")
                if isinstance(path, str) and path:
                    paths.add(path)
                else:
                    malformed += 1
            elif name == "code_map":
                calls += 1
            elif name == "run_command":
                argv = arguments.get("argv")
                if isinstance(argv, list) and argv and isinstance(argv[0], str):
                    if argv[0].rsplit("/", 1)[-1] in ("rg", "grep", "find", "git-grep"):
                        searches += 1
                    elif len(argv) > 1 and argv[0] == "git" and argv[1] == "grep":
                        searches += 1
                else:
                    malformed += 1
    return EventCounts(files_read=len(paths), searches=searches, code_map_calls=calls, malformed=malformed)
