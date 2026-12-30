"""Rút gọn output và che dữ liệu nhạy cảm trước khi lưu."""

import hashlib
import re
from collections import deque
from collections.abc import Callable

from aegisflow.api.secret_filter import find_secrets
from aegisflow.contracts.base import Contract, canonical_json


class ProjectionLimits(Contract):
    max_bytes: int = 16384
    head_bytes: int = 4096
    tail_bytes: int = 8192
    match_line_bytes: int = 400
    match_bytes: int = 4000


class Range(Contract):
    first_line: int
    last_line: int
    bytes: int


class Projection(Contract):
    text: str
    omitted: tuple[Range, ...]
    digest: str


DEFAULT_MANDATORY = (
    # Không đòi ranh giới từ ở đầu, để bắt cả AssertionError, TypeError.
    re.compile(rb"(?:errors?|failed|failures?|exception|traceback|assertion|fatal|panic)\b", re.I),
    re.compile(
        rb"(?:\b\d+\s+(?:passed|failed|skipped|passing)\b|\bTests?\s*:\s*\d+|(?m:^ok\s+\S+\s+\d+(?:\.\d+)?s\s*$)|(?m:^PASS\s+\S+\s+\d+(?:\.\d+)?s\s*$))",
        re.I,
    ),
)


def mask_secrets(raw: bytes) -> bytes:
    result = bytearray()
    in_key = False
    for line in raw.splitlines(keepends=True):
        if re.search(rb"-----BEGIN (?:[A-Z0-9]+ )?PRIVATE KEY-----", line):
            in_key = True
        withheld = in_key or bool(find_secrets(line))
        if withheld:
            result.extend(b"[line withheld]\n" if line.endswith(b"\n") else b"[line withheld]")
        else:
            result.extend(line)
        if in_key and re.search(rb"-----END (?:[A-Z0-9]+ )?PRIVATE KEY-----", line):
            in_key = False
    masked = bytes(result)
    if find_secrets(masked):
        return f"[output withheld: {len(raw)} bytes]".encode()
    return masked


def store_masked(write: Callable[[bytes], str]) -> Callable[[bytes], str]:
    def store(raw: bytes) -> str:
        return write(mask_secrets(raw))

    return store


def project_result(
    raw: bytes, exit_code: int | None, limits: ProjectionLimits, mandatory: tuple[re.Pattern[bytes], ...]
) -> Projection:
    decoded = raw.decode("utf-8", "replace")
    if len(decoded.encode()) <= limits.max_bytes:
        text, omitted = decoded, ()
    else:
        # Chỉ giữ ứng viên đầu và cuối; không tích lũy toàn bộ dòng trùng.
        cap = max(1, limits.match_bytes)
        candidates_set: set[tuple[int, int, int]] = set()
        for pattern in mandatory:
            first: list[tuple[int, int, int]] = []
            last: deque[tuple[int, int, int]] = deque(maxlen=cap)
            previous_end = 0
            for match in pattern.finditer(raw):
                if match.start() < previous_end:
                    continue
                start = raw.rfind(b"\n", 0, match.start()) + 1
                end = raw.find(b"\n", match.end())
                end = len(raw) if end < 0 else end + 1
                previous_end = end
                item = (start, end, match.start())
                if len(first) < cap:
                    first.append(item)
                last.append(item)
            candidates_set.update(first)
            candidates_set.update(last)
        candidates = sorted(candidates_set)
        head = min(limits.head_bytes, len(raw))
        tail = min(limits.tail_bytes, len(raw) - head)
        # Ngân sách phân bổ theo byte đã mã hóa, kể cả dòng thông báo.
        while True:
            intervals: list[tuple[int, int]] = [(0, head)]
            selected: list[tuple[int, int]] = []
            used = 0
            queue = deque(candidates)
            left = True
            while queue:
                start, end, match = queue.popleft() if left else queue.pop()
                left = not left
                if end <= head or start >= len(raw) - tail:
                    continue
                start = max(start, head)
                end = min(end, len(raw) - tail)
                if end - start > limits.match_line_bytes:
                    start = max(
                        start, min(match - limits.match_line_bytes // 2, end - limits.match_line_bytes)
                    )
                    end = min(end, start + limits.match_line_bytes)
                size = len(raw[start:end].decode("utf-8", "replace").encode())
                if size > limits.match_line_bytes:
                    low, high = start, end
                    while low < high:
                        middle = (low + high + 1) // 2
                        if (
                            len(raw[start:middle].decode("utf-8", "replace").encode())
                            <= limits.match_line_bytes
                        ):
                            low = middle
                        else:
                            high = middle - 1
                    end = low
                    size = len(raw[start:end].decode("utf-8", "replace").encode())
                if used + size <= limits.match_bytes:
                    selected.append((start, end))
                    used += size
            intervals += sorted(selected)
            intervals.append((len(raw) - tail, len(raw)))
            merged: list[tuple[int, int]] = []
            for start, end in intervals:
                while start < end and start > 0 and raw[start] & 0xC0 == 0x80:
                    start += 1
                while end > start and end < len(raw) and raw[end] & 0xC0 == 0x80:
                    end -= 1
                if merged and start <= merged[-1][1]:
                    merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
                else:
                    merged.append((start, end))
            pieces: list[str] = []
            gaps: list[Range] = []
            pos = 0
            line = 1
            for start, end in merged:
                if start > pos:
                    gap_data = raw[pos:start]
                    first_line = line
                    line += gap_data.count(b"\n")
                    last_line = line - (1 if gap_data.endswith(b"\n") else 0)
                    gaps.append(Range(first_line=first_line, last_line=last_line, bytes=start - pos))
                    pieces.append(f"\n... lines {first_line}-{last_line} omitted ({start - pos} bytes) ...\n")
                part = raw[start:end]
                pieces.append(part.decode("utf-8", "replace"))
                line += part.count(b"\n")
                pos = end
            text = "".join(pieces)
            if len(text.encode()) <= limits.max_bytes:
                omitted = tuple(gaps)
                break
            if candidates:
                keep = len(candidates) // 2
                candidates = candidates[: (keep + 1) // 2] + (candidates[-(keep // 2) :] if keep // 2 else [])
            elif head or tail:
                head = head * 3 // 4
                tail = tail * 3 // 4
            else:
                text = ""
                omitted = (Range(first_line=1, last_line=raw.count(b"\n") + 1, bytes=len(raw)),)
                break
    digest = hashlib.sha256(
        canonical_json({"text": text, "omitted": [r.model_dump() for r in omitted], "exit_code": exit_code})
    ).hexdigest()
    return Projection(text=text, omitted=omitted, digest=digest)
