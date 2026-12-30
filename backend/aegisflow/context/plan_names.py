"""Tên mà plan được dùng nhưng do cấu hình định nghĩa: bộ test và trạng thái giao diện.

Bước lập plan được cho biết danh sách, và bản nộp dùng tên lạ bị trả lại ngay. Không kiểm ở đây thì
lỗi chỉ lộ sau khi chủ dự án đã duyệt, lúc `verify` hoặc bước kiểm giao diện không tìm thấy tên đó.
"""

from dataclasses import dataclass

from aegisflow.context.outputs import OutputRejected, Problem
from aegisflow.library.packages import normal


@dataclass(frozen=True)
class PlanNames:
    suites: tuple[str, ...] | None
    ui_states: tuple[str, ...] | None = None  # None: project chưa có cấu hình giao diện
    known_packages: frozenset[tuple[str, str]] = frozenset()
    existing_packages: frozenset[tuple[str, str]] = frozenset()

    package_lines: tuple[str, ...] = ()

    def lines(self) -> tuple[str, ...]:
        lines = []
        if self.suites is not None:
            lines.append(
                "Names you may use in required_suites (a suite name, never a test file path): "
                + ", ".join(self.suites)
            )
        if self.ui_states is not None:
            lines.append(
                "Names you may use in ui.states (describe any other state in goal): "
                + ", ".join(self.ui_states)
            )
        return (*lines, *self.package_lines)

    def check(self, name: str, draft: object) -> None:
        if name != "plan" or not isinstance(draft, dict):
            return
        problems = [
            Problem(f"required_suites[{i}]", "suite_unknown")
            for i, suite in enumerate(draft.get("required_suites") or ())
            if self.suites is not None and not str(suite).startswith("library:") and suite not in self.suites
        ]
        if self.ui_states is not None:
            for i, task in enumerate(draft.get("tasks") or ()):
                ui = task.get("ui") if isinstance(task, dict) else None
                problems += [
                    Problem(f"tasks[{i}].ui.states[{j}]", "ui_state_unknown")
                    for j, state in enumerate((ui or {}).get("states") or ())
                    if state not in self.ui_states
                ]
        seen: set[tuple[str, str]] = set()
        for i, entry in enumerate(draft.get("outside_library") or ()):
            if not isinstance(entry, dict):
                continue
            kind = str(entry.get("ecosystem", ""))
            key = (kind, normal(kind, str(entry.get("name", ""))))
            code = (
                "package_duplicate"
                if key in seen
                else "package_existing"
                if key in self.existing_packages
                else "package_known"
                if key in self.known_packages
                else None
            )
            seen.add(key)
            if code:
                problems.append(Problem(f"outside_library[{i}].name", code))
        if problems:
            raise OutputRejected(tuple(problems))
