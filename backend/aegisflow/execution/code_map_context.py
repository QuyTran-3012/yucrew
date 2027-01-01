"""Chọn bản đồ đúng phạm vi và giới hạn thời gian cho một stage."""

import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from sqlalchemy import Engine, select

from aegisflow.api.secret_filter import find_secrets
from aegisflow.context.code_map import (
    _SAFE_NAME,
    CodeMap,
    _display_path,
    _path,
    build_code_map,
    section_tokens,
)
from aegisflow.context.globs import matches
from aegisflow.context.projection import mask_secrets
from aegisflow.context.source_tree import SourceTree, is_protected
from aegisflow.contracts.artifacts import ContextPack, PlanTask
from aegisflow.db import tables as t
from aegisflow.execution.adapter import StageInput
from aegisflow.orchestration.code_graph import graph_identity, state
from aegisflow.runtime.code_graph import QueryResult, _indexable, query_many
from aegisflow.runtime.output import ToolOutput

Stage = Literal["plan", "implement", "reproduce", "review"]
QUESTION_SECONDS = 20.0
MAP_SECONDS = 60.0


def _mentioned(path: str, text: str) -> bool:
    return re.search(r"(?<![\w./-])" + re.escape(path) + r"(?![\w./-])", text) is not None


def stage_kind(outputs: frozenset[str]) -> Stage | None:
    if "plan" in outputs:
        return "plan"
    if "repro" in outputs:
        return "reproduce"
    if "diff" in outputs:
        return "implement"
    if "review" in outputs:
        return "review"
    return None


def make_map(
    engine: Engine,
    *,
    clone: Path,
    data_dir: Path,
    install: str | None,
    stage_input: StageInput,
    kind: Stage,
    commit: str,
    pack: ContextPack,
    task: PlanTask | None,
    changed_files: tuple[str, ...],
    enabled: bool,
    budget: int,
    stop: Callable[[], bool],
    query: Callable[..., tuple[QueryResult, ...]] = query_many,
    on_ready: Callable | None = None,
) -> CodeMap:
    if not enabled:
        return CodeMap(text=None, reason="off")
    try:
        tree = SourceTree(clone, commit)
        paths = tuple(
            p.path
            for p in tree.paths()
            if p.kind == "file"
            and _indexable(p.path)
            and not is_protected(p.path)
            and not find_secrets(p.path.encode())
        )
        if len(paths) < 30:
            return CodeMap(text=None, reason="small_repository")
        with engine.begin() as conn:
            repository = conn.scalar(
                select(t.repository_binding.c.id).where(
                    t.repository_binding.c.project_id == stage_input.project_id,
                    t.repository_binding.c.archived_at.is_(None),
                )
            )
            if repository is None:
                return CodeMap(text=None, reason="unavailable")
            graph = state(conn, data_dir, stage_input.project_id, repository, commit)
        status = graph["state"]
        code_files = graph.get("codeFiles")
        if code_files is not None and code_files < 30:
            return CodeMap(text=None, reason="small_repository")
        if status != "ready":
            reason = "off" if status == "off" else "failed" if status == "failed" else "not_ready"
            return CodeMap(text=None, reason=reason)
        if install is None:
            return CodeMap(text=None, reason="unavailable")
        identity = graph_identity(stage_input.project_id, repository)
        if on_ready is not None:

            def question(kind: str, name: str, cancelled: Callable[[], bool] = stop) -> ToolOutput:
                # Mỗi câu một hạn riêng: riêng nạp bản đồ đã mất khoảng 7 giây.
                if cancelled():
                    return ToolOutput(1, "unavailable", "", False, False)
                started = time.monotonic()
                try:
                    answers = query(
                        clone,
                        data_dir,
                        identity,
                        commit,
                        ((kind, name),),
                        install=install,
                        stop=lambda: stop() or cancelled(),
                        deadline_s=QUESTION_SECONDS,
                    )
                    if stop() or cancelled() or time.monotonic() - started >= QUESTION_SECONDS:
                        return ToolOutput(1, "unavailable", "", True, False)
                    result = answers[0]
                    lines = [result.state]
                    incomplete = result.incomplete
                    for item in result.items:
                        if not item.path or not _path(item.path) or not item.line:
                            incomplete = True
                            continue
                        symbol = item.name if item.name and _SAFE_NAME.fullmatch(item.name) else "unknown"
                        if item.name and symbol == "unknown" and item.name != "unknown":
                            incomplete = True
                        guess = " (guess)" if kind in ("callers", "importers", "tests") else ""
                        lines.append(f"{_display_path(item.path)}:{item.line} {symbol}{guess}")
                    if incomplete:
                        lines.append("incomplete")
                    if result.truncated:
                        lines.append("truncated")
                    return ToolOutput(
                        1 if result.state == "failed" else 0, "\n".join(lines), "", False, result.truncated
                    )
                except Exception:
                    return ToolOutput(1, "unavailable", "", False, False)

            on_ready(question)
        text = stage_input.title + " " + (stage_input.description or "")
        named = tuple(p for p in paths if _mentioned(p, text))
        symbols = tuple(
            dict.fromkeys(
                name
                for names in pack.symbols.values()
                for name in names
                if re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", text)
            )
        )
        files = (
            named
            if kind == "plan"
            else changed_files
            if kind == "review"
            else tuple(
                p for p in paths if task and any(matches(p, pattern) for pattern in task.allowed_files)
            )
        )
        failure_text = " ".join(
            value.content.decode("utf-8", "replace")
            for name, value in stage_input.feedback.items()
            if name not in ("diff", "patch", "screenshots")
        )
        if kind == "reproduce":
            failure_text += " " + text
        if stage_input.last_error:
            failure_text += " " + " ".join(stage_input.last_error.items)
        failures = tuple(p for p in paths if _mentioned(p, failure_text))
        deadline = time.monotonic() + MAP_SECONDS
        answered = False
        attempted = False

        def ask(questions: tuple[tuple[str, str | None], ...]) -> tuple[QueryResult, ...]:
            nonlocal answered, attempted
            attempted = True
            remaining = deadline - time.monotonic()
            if remaining <= 0 or stop():
                return ()
            try:
                result = query(
                    clone,
                    data_dir,
                    identity,
                    commit,
                    questions,
                    install=install,
                    stop=stop,
                    deadline_s=remaining,
                )
            except Exception:
                return ()
            if stop() or time.monotonic() >= deadline:
                return ()
            answered |= any(item.state != "failed" for item in result)
            return result

        result = build_code_map(
            kind,
            ask,
            files=files,
            symbols=symbols,
            failure_files=failures or None,
            budget=budget,
            code_files=code_files if code_files is not None else len(paths),
        )
        if stop() or (attempted and not answered):
            return CodeMap(text=None, reason="unavailable")
        if result.text is not None:
            masked = mask_secrets(result.text.encode()).decode()
            if section_tokens(masked) > min(budget, 1500):
                return CodeMap(text=None, reason="budget_too_small")
            return result.model_copy(update={"text": masked})
        return result
    except Exception:
        return CodeMap(text=None, reason="unavailable")
