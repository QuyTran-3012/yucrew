"""So khớp và kiểm tra giao của các glob đường dẫn."""

import fnmatch
from collections import deque
from functools import cache


def _segment(name: str, pattern: str) -> bool:
    # So nguyên văn trước: `app/[id]/page.tsx` của Next là tên thư mục, không phải lớp ký tự.
    return name == pattern or fnmatch.fnmatchcase(name, pattern)


def matches(path: str, pattern: str) -> bool:
    parts, patterns = path.split("/"), pattern.split("/")

    @cache
    def walk(i: int, j: int) -> bool:
        if j == len(patterns):
            return i == len(parts)
        if patterns[j] == "**":
            return walk(i, j + 1) or (i < len(parts) and walk(i + 1, j))
        return i < len(parts) and _segment(parts[i], patterns[j]) and walk(i + 1, j + 1)

    return walk(0, 0)


def _tokens(pattern: str) -> list[str]:
    result: list[str] = []
    index = 0
    while index < len(pattern):
        if pattern[index] == "[":
            end = pattern.find("]", index + 1)
            if end >= 0:
                result.append(pattern[index : end + 1])
                index = end + 1
                continue
        result.append(pattern[index])
        index += 1
    return result


def _segment_overlap(left: str, right: str) -> bool:
    if left == right or _segment(left, right) or _segment(right, left):
        return True
    a, b = _tokens(left), _tokens(right)
    alphabet = set("ab01_-é") | {char for char in left + right if char not in "*?[]"}
    pending = deque([(0, 0, False)])
    seen = set(pending)
    while pending:
        i, j, consumed = pending.popleft()
        if i == len(a) and j == len(b) and consumed:
            return True
        if i < len(a) and a[i] == "*":
            state = (i + 1, j, consumed)
            if state not in seen:
                seen.add(state)
                pending.append(state)
        if j < len(b) and b[j] == "*":
            state = (i, j + 1, consumed)
            if state not in seen:
                seen.add(state)
                pending.append(state)
        if i >= len(a) or j >= len(b):
            continue
        if any(fnmatch.fnmatchcase(char, a[i]) and fnmatch.fnmatchcase(char, b[j]) for char in alphabet):
            state = (i if a[i] == "*" else i + 1, j if b[j] == "*" else j + 1, True)
            if state not in seen:
                seen.add(state)
                pending.append(state)
    return False


def overlaps(left: str, right: str) -> bool:
    """Trả về liệu hai glob có ít nhất một đường dẫn chung."""
    a, b = left.split("/"), right.split("/")
    pending = deque([(0, 0, False)])
    seen = set(pending)
    while pending:
        i, j, consumed = pending.popleft()
        if i == len(a) and j == len(b):
            if consumed:
                return True
            continue
        if i < len(a) and a[i] == "**":
            state = (i + 1, j, consumed)
            if state not in seen:
                seen.add(state)
                pending.append(state)
        if j < len(b) and b[j] == "**":
            state = (i, j + 1, consumed)
            if state not in seen:
                seen.add(state)
                pending.append(state)
        if i < len(a) and a[i] == "**":
            state = (i, j + 1, True) if j < len(b) and b[j] != "**" else (i, j, True)
            if state not in seen:
                seen.add(state)
                pending.append(state)
        if j < len(b) and b[j] == "**":
            state = (i + 1, j, True) if i < len(a) and a[i] != "**" else (i, j, True)
            if state not in seen:
                seen.add(state)
                pending.append(state)
        if i < len(a) and j < len(b) and a[i] != "**" and b[j] != "**" and _segment_overlap(a[i], b[j]):
            state = (i + 1, j + 1, True)
            if state not in seen:
                seen.add(state)
                pending.append(state)
    return False
