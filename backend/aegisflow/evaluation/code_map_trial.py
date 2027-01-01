"""Lịch chạy, giới hạn và báo cáo phép đo bản đồ mã."""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Callable
from statistics import median
from typing import Literal, Self

from pydantic import Field, field_validator, model_validator

from aegisflow.context.projection import mask_secrets
from aegisflow.contracts.base import Contract, Counter, Flag
from aegisflow.contracts.entities import ErrorKind
from aegisflow.evaluation.code_map_repository import PINNED_REVISION

Arm = Literal["off", "on"]
Task = Literal["task-1", "task-2"]
State = Literal["passed", "failed", "not_checked"]


class Run(Contract):
    task: Task
    arm: Arm
    round: Counter = 1
    errors: tuple[ErrorKind, ...] = ()
    input_tokens: Counter | None = None
    cache_read_tokens: Counter | None = None
    cache_write_tokens: Counter | None = None
    output_tokens: Counter | None = None
    seconds: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    files_read: Counter | None = None
    searches: Counter | None = None
    code_map_calls: Counter | None = None
    map_tokens: Counter | None = None
    skills_attached: tuple[str, ...] = ()
    skills_skipped: tuple[str, ...] = ()
    skill_files: tuple[str, ...] = ()
    skill_tokens: Counter | None = None
    non_skill_manifest_digests: tuple[str, ...] = ()
    verify: State = "not_checked"
    impact_fixed: Counter | None = None
    impact_checked: Counter | None = None
    impact_broken: Counter | None = None
    impact_unknown: Counter | None = None
    impact_not_checked: Counter | None = None
    hidden_tests: State = "not_checked"
    rework_rounds: Counter | None = None
    stop_code: Literal["measurement_map_prompt_missing", "missing_usage", "interrupted"] | None = None
    cut_off: Flag = False

    @model_validator(mode="after")
    def interrupted_is_failure(self) -> Self:
        if self.cut_off:
            object.__setattr__(self, "verify", "failed")
        return self

    @property
    def tokens(self) -> int | None:
        if self.cut_off or self.input_tokens is None or self.output_tokens is None:
            return None
        return self.input_tokens + self.output_tokens


class Slot(Contract):
    task: Task
    arm: Arm
    round: Counter


class Distribution(Contract):
    median: float
    minimum: float
    maximum: float
    known: Counter
    total: Counter


class Report(Contract):
    model: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}$")
    revision: str = Field(default=PINNED_REVISION, pattern=r"^[a-f0-9]{40}$")
    runs: tuple[Run, ...]
    conclusion: Literal["đạt", "không đạt", "chưa chứng minh"]
    completed: Flag

    @field_validator("model")
    @classmethod
    def safe_model(cls, value: str) -> str:
        raw = value.encode()
        if mask_secrets(raw) != raw:
            raise ValueError("invalid_model")
        return value


_METRICS = (
    ("tokens", "Tổng token"),
    ("input_tokens", "Token vào"),
    ("cache_read_tokens", "Token đọc cache"),
    ("cache_write_tokens", "Token ghi cache"),
    ("output_tokens", "Token ra"),
    ("seconds", "Giây"),
    ("files_read", "File đọc"),
    ("searches", "Lượt tìm"),
    ("code_map_calls", "Lượt hỏi bản đồ"),
    ("map_tokens", "Token phần bản đồ"),
    ("impact_fixed", "Điểm đã sửa"),
    ("impact_checked", "Điểm đã kiểm"),
    ("impact_broken", "Điểm ảnh hưởng lỗi"),
    ("impact_unknown", "Điểm chưa xác nhận"),
    ("impact_not_checked", "Điểm chưa kiểm được"),
    ("rework_rounds", "Lượt sửa lại"),
)


def schedule(rounds: int) -> tuple[Slot, ...]:
    if rounds < 3:
        raise ValueError("too_few_rounds")
    result: list[Slot] = []
    for number in range(rounds):
        for index, task in enumerate(("task-1", "task-2")):
            arms = ("off", "on") if (number + index) % 2 == 0 else ("on", "off")
            result.extend(Slot(task=task, arm=arm, round=number + 1) for arm in arms)
    return tuple(result)


def run_schedule(
    slots: tuple[Slot, ...], *, expect_per_run: int, max_tokens: int, execute: Callable[[Slot], Run]
) -> tuple[Run, ...]:
    if expect_per_run <= 0 or max_tokens <= 0:
        raise ValueError("invalid_budget")
    if len(slots) * expect_per_run > max_tokens:
        raise ValueError("estimate_exceeds_limit")
    spent = 0
    runs: list[Run] = []
    for slot in slots:
        if spent + expect_per_run > max_tokens:
            break
        try:
            run = execute(slot)
        except Exception as error:
            message = mask_secrets(str(error).encode()).decode(errors="replace")
            message = re.sub(r"(?:/[^\s'\"]+)+", "[path withheld]", message)
            message = " ".join(message.split())[:400]
            print(f"measurement_exception={type(error).__name__} message={message}", file=sys.stderr)
            if str(error) in {
                "measurement_source_revision_unavailable",
                "measurement_temporary_path_unsafe",
                "measurement_cleanup_unsafe",
            }:
                raise
            guard = isinstance(error, ValueError) and str(error) == "measurement_map_prompt_missing"
            run = Run(
                task=slot.task,
                arm=slot.arm,
                round=slot.round,
                errors=() if guard else (ErrorKind.CRASH,),
                stop_code="measurement_map_prompt_missing" if guard else None,
                cut_off=True,
            )
        if (run.task, run.arm) != (slot.task, slot.arm):
            raise ValueError("wrong_slot")
        if run.tokens is None and run.stop_code is None:
            code = "missing_usage" if run.input_tokens is None or run.output_tokens is None else "interrupted"
            run = run.model_copy(update={"verify": "failed", "stop_code": code, "cut_off": True})
        runs.append(run)
        if run.tokens is not None:
            spent += run.tokens
        print(f"round={slot.round} task={slot.task} arm={slot.arm} tokens={spent}/{max_tokens}", flush=True)
        if run.tokens is None:
            break
        if spent >= max_tokens:
            break
    return tuple(runs)


def distribution(values: tuple[float | int | None, ...]) -> Distribution | None:
    known = tuple(value for value in values if value is not None)
    if not known:
        return None
    return Distribution(
        median=median(known), minimum=min(known), maximum=max(known), known=len(known), total=len(values)
    )


def conclusion(runs: tuple[Run, ...], *, completed: bool) -> Literal["đạt", "không đạt", "chưa chứng minh"]:
    if not completed:
        return "chưa chứng minh"
    uncertain = False
    for task in ("task-1", "task-2"):
        off = tuple(run for run in runs if run.task == task and run.arm == "off")
        on = tuple(run for run in runs if run.task == task and run.arm == "on")
        if len(off) < 3 or len(on) < 3 or len(off) != len(on):
            uncertain = True
            continue
        for field in ("verify", "hidden_tests"):
            off_pass = sum(getattr(run, field) == "passed" for run in off)
            on_pass = sum(getattr(run, field) == "passed" for run in on)
            if any(getattr(run, field) == "not_checked" for run in (*off, *on)):
                uncertain = True
            elif on_pass < off_pass:
                return "không đạt"
            elif on_pass != len(on) or off_pass != len(off):
                uncertain = True
        off_tokens = distribution(tuple(run.tokens for run in off))
        on_tokens = distribution(tuple(run.tokens for run in on))
        if (
            off_tokens is None
            or on_tokens is None
            or off_tokens.known != len(off)
            or on_tokens.known != len(on)
        ):
            uncertain = True
        elif on_tokens.minimum > off_tokens.maximum:
            return "không đạt"
        elif on_tokens.maximum >= off_tokens.minimum or on_tokens.median >= off_tokens.median:
            uncertain = True
    return "chưa chứng minh" if uncertain else "đạt"


def report(model: str, runs: tuple[Run, ...], *, completed: bool) -> Report:
    return Report(
        model=model, runs=runs, conclusion=conclusion(runs, completed=completed), completed=completed
    )


def render(value: Report) -> tuple[str, str]:
    raw = json.dumps(value.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n"
    lines = []
    for task in ("task-1", "task-2"):
        lines.extend(
            [
                f"\n### {task}",
                "",
                "| Chỉ số | Tắt: trung vị (nhỏ nhất–lớn nhất) | Bật: trung vị (nhỏ nhất–lớn nhất) |",
                "| --- | ---: | ---: |",
            ]
        )
        for field, label in _METRICS:
            cells = []
            for arm in ("off", "on"):
                selected = tuple(run for run in value.runs if run.task == task and run.arm == arm)
                spread = distribution(tuple(getattr(run, field) for run in selected))
                cells.append(
                    "Chưa có số liệu"
                    if spread is None
                    else (
                        f"{spread.median:g} ({spread.minimum:g}–{spread.maximum:g}); "
                        f"{spread.known}/{spread.total}"
                    )
                )
            lines.append(f"| {label} | {cells[0]} | {cells[1]} |")
        for field, label in (("verify", "Verify đạt"), ("hidden_tests", "Test ẩn đạt")):
            cells = []
            for arm in ("off", "on"):
                selected = tuple(run for run in value.runs if run.task == task and run.arm == arm)
                passed = sum(getattr(run, field) == "passed" for run in selected)
                cells.append(f"{passed}/{len(selected)}" if selected else "Chưa có số liệu")
            lines.append(f"| {label} | {cells[0]} | {cells[1]} |")
    for run in value.runs:
        if run.stop_code:
            errors = ", ".join(error.value for error in run.errors) or "none"
            lines.append(f"\nDừng: vòng {run.round}, {run.task}, {run.arm}: {run.stop_code}; lỗi: {errors}.")
    lines.append(f"\nQuy tắc token giảm và chất lượng không giảm: **{value.conclusion}**.")
    return raw, "\n".join(lines) + "\n"
