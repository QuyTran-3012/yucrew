"""Run paired skill measurements through the code map worker."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Literal, cast

from aegisflow.contracts.base import Contract, Counter, Flag
from aegisflow.evaluation.code_map_trial import Run
from aegisflow.evaluation.skill_measurement import SkillGroupError, load_skill_groups, require_group
from aegisflow.settings import Settings

Arm = Literal["off", "on"]
Task = Literal["task-1", "task-2"]


class SkillMeasurementError(ValueError):
    pass


class SkillSlot(Contract):
    group: str
    task: Task
    arm: Arm
    round: Counter


class SkillRun(Contract):
    group: str
    result: Run


class SkillReport(Contract):
    model: str
    runs: tuple[SkillRun, ...]
    verdicts: tuple[tuple[str, str], ...]
    completed: Flag


def skill_schedule(root: Path, groups: tuple[str, ...], runs: int) -> tuple[SkillSlot, ...]:
    if runs < 3:
        raise SkillMeasurementError("too_few_rounds")
    data = load_skill_groups(root)
    result: list[SkillSlot] = []
    for group_name in groups:
        group = data.groups.get(group_name)
        if group is None:
            raise SkillMeasurementError("unknown_group")
        try:
            require_group(root, group_name)
        except SkillGroupError as error:
            raise SkillMeasurementError(str(error)) from error
        if group.stage in {"system_design", "system_design_review"}:
            raise SkillMeasurementError("stage_missing")
        if not group.tasks:
            raise SkillMeasurementError("tasks_missing")
        for number in range(runs):
            for index, task in enumerate(group.tasks):
                arms = ("off", "on") if (number + index) % 2 == 0 else ("on", "off")
                result.extend(
                    SkillSlot(group=group_name, task=cast(Task, task), arm=arm, round=number + 1)
                    for arm in arms
                )
    return tuple(result)


def validate_request(
    root: Path,
    groups: tuple[str, ...],
    *,
    runs: int,
    expect_per_run: int,
    max_tokens: int,
    only_one: tuple[str, str] | None = None,
) -> tuple[SkillSlot, ...]:
    if expect_per_run <= 0 or max_tokens <= 0:
        raise SkillMeasurementError("invalid_budget")
    slots = skill_schedule(root, groups, runs)
    if only_one is not None:
        arm, task = only_one
        if arm not in ("off", "on") or task not in ("task-1", "task-2"):
            raise SkillMeasurementError("invalid_slot")
        slots = tuple(slot for slot in slots if (slot.arm, slot.task) == (arm, task))[:1]
        if not slots:
            raise SkillMeasurementError("slot_not_scheduled")
    estimate = len(slots) * expect_per_run
    if estimate > max_tokens:
        raise SkillMeasurementError("estimate_exceeds_limit")
    return slots


def validate_run(group_name: str, arm: str, run: Run) -> None:
    group = load_skill_groups(Path(__file__).resolve().parents[3]).groups[group_name]
    if arm == "on" and not all(skill in run.skills_attached for skill in group.skills):
        raise SkillMeasurementError("skill_not_selected")
    if arm == "off" and any(skill in run.skills_attached for skill in group.skills):
        raise SkillMeasurementError("skill_attached_in_off_arm")


def _verdict(records: tuple[SkillRun, ...]) -> str:
    by_arm = {arm: tuple(item.result for item in records if item.result.arm == arm) for arm in ("off", "on")}
    if any(not by_arm[arm] for arm in by_arm):
        return "chưa chứng minh"
    if any(item.result.errors for item in records):
        return "chưa chứng minh"
    off_faults = tuple(1 if run.hidden_tests == "failed" else 0 for run in by_arm["off"])
    on_faults = tuple(1 if run.hidden_tests == "failed" else 0 for run in by_arm["on"])
    off_rework = tuple(run.rework_rounds for run in by_arm["off"] if run.rework_rounds is not None)
    on_rework = tuple(run.rework_rounds for run in by_arm["on"] if run.rework_rounds is not None)
    if len(off_rework) != len(by_arm["off"]) or len(on_rework) != len(by_arm["on"]):
        return "chưa chứng minh"
    from statistics import median

    fewer = median(on_faults) < median(off_faults) or median(on_rework) < median(off_rework)
    no_worse = median(on_faults) <= median(off_faults) and median(on_rework) <= median(off_rework)
    if fewer and no_worse:
        return "bật"
    off_tokens = tuple(run.skill_tokens for run in by_arm["off"] if run.skill_tokens is not None)
    on_tokens = tuple(run.skill_tokens for run in by_arm["on"] if run.skill_tokens is not None)
    if on_tokens and off_tokens and median(on_tokens) > median(off_tokens) and not fewer:
        return "để tắt"
    return "chưa chứng minh"


def render(report: SkillReport) -> tuple[str, str]:
    raw = json.dumps(report.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n"
    lines = ["| Nhóm | Tắt | Bật | Kết luận |", "| --- | ---: | ---: | --- |"]
    for group, verdict in report.verdicts:
        values = []
        for arm in ("off", "on"):
            selected = tuple(
                entry.result for entry in report.runs if entry.group == group and entry.result.arm == arm
            )
            if not selected:
                values.append("Chưa có số liệu")
                continue
            files = sorted({path for item in selected for path in item.skill_files})
            attached = sorted({skill for item in selected for skill in item.skills_attached})
            tokens = [item.skill_tokens for item in selected if item.skill_tokens is not None]
            token_median = int(__import__("statistics").median(tokens)) if tokens else "Chưa có số liệu"
            values.append(
                f"{len(selected)} lượt; skill: {', '.join(attached) or 'không'}; "
                f"file: {', '.join(files) or 'không'}; token skill trung vị: {token_median}"
            )
        lines.append(f"| {group} | {values[0]} | {values[1]} | {verdict} |")
    return raw, "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Đo nhóm skill bằng worker thật và CLI giả khi dry-run.")
    parser.add_argument("--group", required=True)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--expect-per-run", type=int, required=True)
    parser.add_argument("--max-tokens", type=int, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--only-one", nargs=2, metavar=("ARM", "TASK"))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        root = Path(__file__).resolve().parents[3]
        groups = (args.group,)
        only_one = tuple(args.only_one) if args.only_one else None
        slots = validate_request(
            root,
            groups,
            runs=args.runs,
            expect_per_run=args.expect_per_run,
            max_tokens=args.max_tokens,
            only_one=only_one,  # type: ignore[arg-type]
        )
        if args.out.exists():
            raise SkillMeasurementError("output_exists")
        if not args.dry_run:
            base = Settings.from_env(os.environ)
            if base.execution != "claude":
                raise SkillMeasurementError("real_runtime_required")
        else:
            base = Settings(database_url="unused", data_dir=Path("/tmp/measurement"), execution="claude")
        scratch_url = os.environ.get("YUCREW_TEST_DATABASE_URL")
        if scratch_url is None:
            raise SkillMeasurementError("scratch_database_required")
        cli = "claude"
        model = "fake-cli" if args.dry_run else base.model_for(cli, "strong")
        args.out.mkdir(parents=True, mode=0o700)
        from aegisflow.evaluation.code_map_trial import Slot
        from aegisflow.evaluation.code_map_worker import execute

        records: list[SkillRun] = []
        spent = 0
        for slot in slots:
            if spent + args.expect_per_run > args.max_tokens:
                break
            print(f"round={slot.round} group={slot.group} arm={slot.arm} task={slot.task}", flush=True)
            run = execute(
                Slot(task=slot.task, arm=slot.arm, round=slot.round),
                root=root,
                scratch_url=scratch_url,
                base=base,
                dry_run=args.dry_run,
                cli=cli,
                skill_group=slot.group,
            )
            try:
                validate_run(slot.group, slot.arm, run)
            except SkillMeasurementError:
                run = run.model_copy(update={"verify": "failed", "hidden_tests": "failed", "cut_off": True})
            records.append(SkillRun(group=slot.group, result=run))
            if run.tokens is None:
                break
            spent += run.tokens
            print(f"tokens={spent}/{args.max_tokens}", flush=True)
        complete = len(records) == len(slots) and all(not item.result.cut_off for item in records)
        verdicts = ((args.group, _verdict(tuple(records))),)
        value = SkillReport(model=model, runs=tuple(records), verdicts=verdicts, completed=complete)
        raw, markdown = render(value)
        (args.out / "report.json").write_text(raw)
        (args.out / "report.md").write_text(markdown)
        print(markdown, end="")
        return 0 if complete else 1
    except Exception as error:
        allowed = {
            "too_few_rounds",
            "invalid_budget",
            "invalid_slot",
            "slot_not_scheduled",
            "estimate_exceeds_limit",
            "output_exists",
            "scratch_database_required",
            "real_runtime_required",
            "unknown_group",
            "tasks_missing",
            "stage_missing",
            "skill_missing",
            "skill_config_missing",
            "skill_not_selected",
            "skill_attached_in_off_arm",
        }
        code = (
            str(error)
            if isinstance(error, (ValueError, SkillGroupError)) and str(error) in allowed
            else type(error).__name__
        )
        print(f"measurement_failed:{code}", file=sys.stderr)
        return 2
