from __future__ import annotations

import hashlib
import json
import math
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Literal

import yaml

from aegisflow.contracts.base import Contract
from aegisflow.knowledge.search import Entry, Query, SearchResult, in_scope, search


class EvalQuery(Contract):
    query: Query
    expected: tuple[str, ...]


class Miss(Contract):
    query_index: int
    entry_id: str | None
    query: str
    reason: Literal["not_matched", "ranked_low", "budget", "error"]


class RetrievalReport(Contract):
    hits: int
    total: int
    coverage_found: int
    coverage_total: int
    wrong_answers: int
    no_answer_total: int
    leaks: int
    p50_ms: float
    p95_ms: float
    tokens: int
    misses: tuple[Miss, ...]
    digest: str


Strategy = Callable[..., SearchResult]


def none(entries: tuple[Entry, ...], query: Query, *, max_tokens: int) -> SearchResult:
    return SearchResult(hits=(), dropped={}, reason="no_match", tokens=0)


def evaluate_retrieval(
    entries: tuple[Entry, ...], queries: tuple[EvalQuery, ...], strategy: Strategy, max_tokens: int
) -> RetrievalReport:
    hits = coverage = wrong = leaks = tokens = 0
    times: list[float] = []
    misses: list[Miss] = []
    by_id = {entry.id: entry for entry in entries}
    for index, case in enumerate(queries, 1):
        start = time.perf_counter()
        error = False
        try:
            result = strategy(entries, case.query, max_tokens=max_tokens)
        except Exception:
            error = True
            result = SearchResult(hits=(), dropped={}, reason="no_match", tokens=0)
        times.append((time.perf_counter() - start) * 1000)
        found = {hit.id for hit in result.hits}
        leaks += sum(1 for hit in result.hits if hit.id not in by_id or in_scope(by_id[hit.id], case.query))
        tokens += result.tokens
        matched = found & set(case.expected)
        hits += bool(matched)
        coverage += len(matched)
        wrong += bool(found or error) if not case.expected else False
        if error and not case.expected:
            misses.append(Miss(query_index=index, entry_id=None, query=case.query.text, reason="error"))
        for item in case.expected:
            if item not in found:
                reason: Literal["not_matched", "ranked_low", "budget", "error"] = "not_matched"
                if error:
                    reason = "error"
                elif item in result.over_budget:
                    reason = "budget"
                elif result.reason is None:
                    reason = "ranked_low"
                misses.append(Miss(query_index=index, entry_id=item, query=case.query.text, reason=reason))
    times.sort()

    def percentile(p: float) -> float:
        return times[max(0, math.ceil(len(times) * p) - 1)] if times else 0.0

    raw = json.dumps(
        [[e.model_dump(mode="json") for e in entries], [q.model_dump(mode="json") for q in queries]],
        sort_keys=True,
        ensure_ascii=False,
    )
    return RetrievalReport(
        hits=hits,
        total=sum(bool(q.expected) for q in queries),
        no_answer_total=sum(not q.expected for q in queries),
        coverage_found=coverage,
        coverage_total=sum(len(q.expected) for q in queries),
        wrong_answers=wrong,
        leaks=leaks,
        p50_ms=percentile(0.5),
        p95_ms=percentile(0.95),
        tokens=tokens,
        misses=tuple(misses),
        digest=hashlib.sha256(raw.encode()).hexdigest(),
    )


def validate_corpus(entries: tuple[Entry, ...]) -> None:
    sentences: dict[str, list[Entry]] = {}
    for entry in entries:
        if not 60 <= len(entry.body.split()) <= 200:
            raise ValueError("invalid corpus")
        if entry.state != "approved":
            continue
        for sentence in re.split(r"(?<=[.!?])\s+", entry.body):
            words = re.findall(r"\w+", sentence.casefold())
            if len(words) < 6:
                continue
            key = " ".join(words)
            for other in sentences.get(key, []):
                projects_overlap = (
                    entry.project_id is None
                    or other.project_id is None
                    or entry.project_id == other.project_id
                )
                stacks_overlap = bool(set(entry.stacks) & set(other.stacks))
                if projects_overlap and stacks_overlap and entry.id != other.id:
                    raise ValueError("invalid corpus")
            sentences.setdefault(key, []).append(entry)


def load_corpus(root: Path) -> tuple[tuple[Entry, ...], tuple[EvalQuery, ...]]:
    entries = []
    for path in sorted((root / "entries").glob("*.md")):
        raw = path.read_text(encoding="utf-8")
        _, front, body = raw.split("---", 2)
        data = yaml.safe_load(front)
        if not isinstance(data, dict) or set(data) != {
            "id",
            "version",
            "project_id",
            "stacks",
            "version_range",
            "tags",
            "title",
            "state",
            "source",
        }:
            raise ValueError("invalid corpus")
        data.pop("source")
        data["body"] = body.strip()
        data["digest"] = hashlib.sha256(raw.encode()).hexdigest()
        entry = Entry.model_validate(data)
        if entry.id != path.stem:
            raise ValueError("invalid corpus")
        entries.append(entry)
    cases = tuple(
        EvalQuery.model_validate(item) for item in yaml.safe_load((root / "queries.yaml").read_text())
    )
    ids = [entry.id for entry in entries]
    if len(ids) != len(set(ids)) or not cases or any(set(q.expected) - set(ids) for q in cases):
        raise ValueError("invalid corpus")
    validate_corpus(tuple(entries))
    return tuple(entries), cases


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        entries, queries = load_corpus(Path(__file__).resolve().parents[3] / "evals/retrieval/1")
        reports = {
            name: evaluate_retrieval(entries, queries, strategy, 3000)
            for name, strategy in (("none", none), ("bm25", search))
        }
    except (OSError, ValueError, TypeError, KeyError, yaml.YAMLError):
        print("invalid corpus")
        return 1
    if args.json:
        print(
            json.dumps(
                {key: value.model_dump(mode="json") for key, value in reports.items()},
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print("strategy  hits/total  wrong/no-answer  leaks")
        for name, report in reports.items():
            print(
                f"{name:8}  {report.hits}/{report.total}  "
                f"{report.wrong_answers}/{report.no_answer_total}  {report.leaks}"
            )
            for miss in report.misses:
                print(f"  {miss.reason}: {miss.query} ({miss.entry_id})")
    return int(any(report.leaks for report in reports.values()))


if __name__ == "__main__":
    raise SystemExit(main())
