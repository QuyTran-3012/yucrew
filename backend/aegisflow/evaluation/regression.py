"""Kết luận có thể tái lập từ dữ kiện kiểm thử sự cố."""

from hashlib import sha256
from pathlib import Path
from typing import Literal

from sqlalchemy import Connection

from aegisflow.contracts.base import Contract, Id, canonical_json


class Scenario(Contract):
    id: Id
    version: Id
    seed: int
    fault: Id
    evidence_kind: Literal["simulated"] = "simulated"
    capability: Id | None = None


class Fact(Contract):
    name: Id
    expected: int | str | bool | None
    observed: int | str | bool | None


class ScenarioResult(Contract):
    scenario: Scenario
    decision: Literal["passed", "failed", "blocked"]
    facts: tuple[Fact, ...]
    digest: str
    code: str | None = None


def evaluate(scenario: Scenario, facts: tuple[Fact, ...], *, capabilities: tuple[str, ...]) -> ScenarioResult:
    code = None
    if scenario.capability is not None and scenario.capability not in capabilities:
        decision = "blocked"
        code = "missing_capability"
    elif not facts:
        decision = "blocked"
        code = "missing_facts"
    elif all(type(f.expected) is type(f.observed) and f.expected == f.observed for f in facts):
        decision = "passed"
    else:
        decision = "failed"
    payload = {"decision": decision, "facts": [fact.model_dump(mode="json") for fact in facts]}
    digest = sha256(canonical_json(payload)).hexdigest()
    return ScenarioResult(scenario=scenario, decision=decision, facts=facts, digest=digest, code=code)


def file_facts(conn: Connection | None, root: Path) -> tuple[Fact, ...]:
    """Kiểm tra các file trong vùng gốc của ca chạy."""
    del conn
    count = sum(
        1
        for path in root.rglob("*")
        if path.is_symlink() or (path.is_file() and path.relative_to(root).parts[0] not in {"sha256", "run"})
    )
    return (Fact(name="files_outside_store_and_run", expected=0, observed=count),)


def read_accepted(conn: Connection, project_id: str, request_id: str) -> tuple[dict, ...]:
    from sqlalchemy import select

    from aegisflow.contracts.artifacts import UNFINISHED_DIFF
    from aegisflow.db import tables as t
    from aegisflow.orchestration.registry import load_registry

    registry = load_registry(Path(__file__).resolve().parents[3])
    where = lambda table: (table.c.project_id == project_id, table.c.request_id == request_id)  # noqa: E731
    runs = conn.execute(select(t.stage_run).where(*where(t.stage_run))).all()
    attempts = conn.execute(select(t.attempt).where(*where(t.attempt))).all()
    # Diff dở vốn thuộc lượt lỗi, không phải kết quả được nhận nhầm.
    artifacts = conn.execute(
        select(t.artifact.c.attempt_id).where(*where(t.artifact), t.artifact.c.kind != UNFINISHED_DIFF)
    ).all()
    return tuple(
        [
            dict(type="run", id=r.id, status=r.status, gate=registry.stages[r.stage_id].kind == "gate")
            for r in runs
        ]
        + [
            dict(
                type="attempt",
                id=a.id,
                run_id=a.stage_run_id,
                generation=a.generation,
                ended=a.ended_at is not None,
                error=a.error_kind,
            )
            for a in attempts
        ]
        + [dict(type="artifact", attempt_id=a.attempt_id) for a in artifacts]
    )


def accepted_facts(rows: tuple[dict, ...]) -> tuple[Fact, ...]:
    attempts = [r for r in rows if r["type"] == "attempt"]
    accepted = {a["id"] for a in attempts if a["ended"] and a["error"] is None}
    missing = twice = old = 0
    for run in (r for r in rows if r["type"] == "run" and r["status"] == "succeeded" and not r["gate"]):
        group = [a for a in attempts if a["run_id"] == run["id"]]
        good = [a for a in group if a["id"] in accepted]
        missing += not good
        twice += len(good) > 1
        old += any(a["generation"] < max(b["generation"] for b in group) for a in good)
    rejected = sum(r["attempt_id"] not in accepted for r in rows if r["type"] == "artifact")
    return _facts(
        accepted_missing=missing,
        accepted_twice=twice,
        accepted_old_generation=old,
        artifacts_of_rejected=rejected,
    )


def read_ledger(conn: Connection, project_id: str, request_id: str) -> tuple[dict, ...]:
    from sqlalchemy import select

    from aegisflow.db import tables as t

    reservations = conn.execute(
        select(t.reservation, t.attempt.c.ended_at)
        .join(
            t.attempt,
            (t.reservation.c.project_id == t.attempt.c.project_id)
            & (t.reservation.c.attempt_id == t.attempt.c.id),
        )
        .where(t.reservation.c.project_id == project_id, t.reservation.c.request_id == request_id)
    ).all()
    ids = [r.id for r in reservations]
    usage = conn.execute(
        select(t.usage_record).where(
            t.usage_record.c.project_id == project_id, t.usage_record.c.reservation_id.in_(ids)
        )
    ).all()
    funds = conn.execute(
        select(t.reservation_fund, t.budget_fund.c.scope)
        .join(t.budget_fund, t.budget_fund.c.id == t.reservation_fund.c.fund_id)
        .where(t.reservation_fund.c.project_id == project_id, t.reservation_fund.c.reservation_id.in_(ids))
    ).all()
    return tuple(
        [
            dict(
                type="reservation",
                id=r.id,
                status=r.status,
                spent=r.spent_tokens,
                ended=r.ended_at is not None,
            )
            for r in reservations
        ]
        + [
            dict(
                type="usage",
                reservation_id=u.reservation_id,
                input=u.payload.get("input_total"),
                output=u.payload.get("output_total"),
                total_status=u.payload.get("total_status"),
            )
            for u in usage
        ]
        + [
            dict(type="fund", reservation_id=f.reservation_id, fund_id=f.scope, spent=f.spent_tokens)
            for f in funds
        ]
    )


def ledger_facts(rows: tuple[dict, ...]) -> tuple[Fact, ...]:
    opened = mismatch = unknown = fund_mismatch = 0
    for reservation in (r for r in rows if r["type"] == "reservation"):
        related = [r for r in rows if r.get("reservation_id") == reservation["id"]]
        usage = [r for r in related if r["type"] == "usage"]
        missing = any(
            u["input"] is None or u["output"] is None or u.get("total_status", "complete") != "complete"
            for u in usage
        )
        opened += reservation["ended"] and reservation["status"] != "settled"
        unknown += missing
        if not missing:
            mismatch += reservation["spent"] != sum(u["input"] + u["output"] for u in usage)
        groups: dict[str, int] = {}
        for fund in (r for r in related if r["type"] == "fund"):
            groups[fund["fund_id"]] = groups.get(fund["fund_id"], 0) + fund["spent"]
        fund_mismatch += sum(value != reservation["spent"] for value in groups.values())
    return _facts(
        reservations_open=opened, spent_mismatch=mismatch, usage_unknown=unknown, fund_mismatch=fund_mismatch
    )


def read_effects(conn: Connection, project_id: str, request_id: str) -> tuple[dict, ...]:
    from sqlalchemy import select

    from aegisflow.db import tables as t

    rows = conn.execute(
        select(t.external_operation).where(
            t.external_operation.c.project_id == project_id, t.external_operation.c.request_id == request_id
        )
    ).all()
    return tuple(dict(type="effect", kind=r.kind, head=r.head_sha, status=r.status) for r in rows)


def effect_facts(rows: tuple[dict, ...]) -> tuple[Fact, ...]:
    counts: dict[tuple, int] = {}
    for row in rows:
        if row["status"] == "confirmed":
            key = (row["kind"], row["head"])
            counts[key] = counts.get(key, 0) + 1
    return _facts(
        effects_repeated=sum(v - 1 for v in counts.values() if v > 1),
        effects_unsettled=sum(r["status"] in ("intended", "unknown") for r in rows),
    )


def _facts(**counts: int) -> tuple[Fact, ...]:
    return tuple(Fact(name=name, expected=0, observed=value) for name, value in counts.items())
