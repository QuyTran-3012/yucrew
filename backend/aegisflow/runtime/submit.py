"""Nhận và kiểm tra bản nháp do model nộp."""

from collections.abc import Callable, Mapping
from copy import deepcopy
from threading import Lock

from aegisflow.context.outputs import OutputRejected, Problem, check_draft


class OutputBox:
    def __init__(self, kinds: frozenset[str], check: Callable[[str, object], None] | None = None):
        self.kinds = kinds
        self._check = check
        self._drafts: dict[str, object] = {}
        self._sizes: dict[str, int] = {}
        self._count = 0
        self._closed = False
        self._lock = Lock()

    def submit(self, name: str, content: str, *, still_valid: Callable[[], bool] = lambda: True) -> None:
        """`still_valid` được hỏi ngay trước khi lưu, để bản nộp sau thu hồi không được giữ."""
        with self._lock:
            if self._closed:
                raise OutputRejected((Problem("", "revoked"),))
            if self._count >= 60:
                raise OutputRejected((Problem("", "too_many_submissions"),))
            self._count += 1
            if name not in self.kinds:
                raise OutputRejected((Problem("", "unknown_output"),))
        try:
            size = len(content.encode("utf-8"))
        except UnicodeError:
            raise OutputRejected((Problem("", "invalid_utf8"),)) from None
        if size > 5 * 1024 * 1024:
            raise OutputRejected((Problem("", "too_large"),))
        draft = check_draft(name, content)
        if self._check is not None:
            self._check(name, draft)
        with self._lock:
            if self._closed or not still_valid():
                raise OutputRejected((Problem("", "revoked"),))
            self._drafts[name] = draft
            self._sizes[name] = size

    def drafts(self) -> Mapping[str, object]:
        with self._lock:
            return deepcopy(self._drafts)

    def missing(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self.kinds - self._drafts.keys()))

    def close(self) -> None:
        with self._lock:
            self._closed = True

    def __repr__(self) -> str:
        with self._lock:
            return f"OutputBox(sizes={self._sizes!r})"
