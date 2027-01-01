"""Tính đề xuất từ các attempt đã kết thúc, không ghi dữ liệu."""

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from sqlalchemy import delete, func, select, text, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Connection, Engine

from aegisflow.context import agent_versions
from aegisflow.context.agent_bundle import AgentVersionError, Bundle, LoadedVersion, materialize
from aegisflow.context.agent_changes import apply_changes
from aegisflow.context.agent_proposals import evidence_query, suggestion_changes
from aegisflow.contracts.base import canonical_json
from aegisflow.db import tables as t
from aegisflow.evaluation import pointer


@dataclass(frozen=True)
class Candidate:
    role: str
    stage_id: str | None
    item: Literal["cli_order", "model_tier", "token_limit"]
    change: dict
    evidence: tuple[tuple[str, str], ...]
    sample_size: int


def _candidate(role: str, stage: str | None, item: Any, value: Any, stats: dict, rows: list) -> Candidate:
    evidence = sorted(
        (entry for row in rows for entry in row.evidence), key=lambda x: (x[2], x[0], x[1]), reverse=True
    )
    return Candidate(
        role,
        stage,
        item,
        {"value": value, "stats": stats},
        tuple((x[0], x[1]) for x in evidence[:50]),
        stats["sample"],
    )


def _cli(role: str, order: tuple, rows: list) -> list[Candidate]:
    if len(order) < 2:
        return []
    groups: dict[Any, dict] = {}
    for row in rows:
        if row.role == role and row.cli in order[:2]:
            groups.setdefault(row.risk, {})[row.cli] = row
    full = [g for g in groups.values() if all(c in g and g[c].sample >= 10 for c in order[:2])]
    if any(g[order[1]].passed * g[order[0]].sample < g[order[0]].passed * g[order[1]].sample for g in full):
        return []
    good = [
        g
        for g in full
        if 5 * (g[order[1]].passed * g[order[0]].sample - g[order[0]].passed * g[order[1]].sample)
        >= g[order[0]].sample * g[order[1]].sample
    ]
    if not good:
        return []
    g = max(good, key=lambda x: (x[order[0]].sample + x[order[1]].sample, str(x[order[0]].risk)))
    first, second = g[order[0]], g[order[1]]
    stats = {
        "rule": "cli",
        "risk": first.risk,
        "sample": first.sample + second.sample,
        "passed": second.passed,
        "otherSample": first.sample,
        "otherPassed": first.passed,
    }
    return [_candidate(role, None, "cli_order", [order[1], order[0], *order[2:]], stats, [first, second])]


def _tier(role: str, rows: list) -> list[Candidate]:
    good = [r for r in rows if r.role == role and r.sample >= 10 and r.passed * 100 < 60 * r.sample]
    if not good:
        return []
    r = max(good, key=lambda x: (x.sample, str(x.risk)))
    return [
        _candidate(
            role,
            None,
            "model_tier",
            "strong",
            {"rule": "tier", "risk": r.risk, "sample": r.sample, "passed": r.passed},
            [r],
        )
    ]


def _tokens(role: str, stage: str, limit: int, cap: int | None, rows: list) -> list[Candidate]:
    good = [r for r in rows if r.stage == stage and r.sample >= 10 and r.near * 10 >= r.sample]
    value = ((limit * 3 + 1999) // 2000) * 1000
    if cap is not None:
        value = min(value, cap)
    if not good or value <= limit:
        return []
    r = max(good, key=lambda x: (x.sample, str(x.risk)))
    return [
        _candidate(
            role,
            stage,
            "token_limit",
            value,
            {
                "rule": "tokens",
                "risk": r.risk,
                "sample": r.sample,
                "passed": r.passed,
                "limit": limit,
                "nearLimit": r.near,
            },
            [r],
        )
    ]


_QUERY = """
WITH base AS (
 SELECT a.project_id, a.id, a.ended_at, a.cli, a.outcome, s.stage_id AS stage,
 (CAST(:roles AS jsonb)->>s.stage_id) AS role,
 (SELECT x->>'risk' FROM plan p
 CROSS JOIN LATERAL jsonb_array_elements(COALESCE(p.payload->'tasks', '[]'::jsonb)) x
 WHERE p.project_id=s.project_id AND p.request_id=s.request_id
 AND p.version=COALESCE(s.plan_version, (SELECT max(p2.version) FROM plan p2
   WHERE p2.project_id=s.project_id AND p2.request_id=s.request_id))
 AND x->>'key'=task.key LIMIT 1) AS risk,
 u.complete, u.tokens, (CAST(:limits AS jsonb)->>s.stage_id)::bigint AS token_limit
 FROM attempt a JOIN stage_run s ON (s.project_id=a.project_id AND s.id=a.stage_run_id)
 LEFT JOIN task ON (task.project_id=s.project_id AND task.id=s.task_id)
 LEFT JOIN LATERAL (
  SELECT bool_and(COALESCE(payload->>'total_status' = 'complete' AND payload->>'input_total' IS NOT NULL
    AND payload->>'output_total' IS NOT NULL, false)) AS complete,
  sum((payload->>'input_total')::bigint + (payload->>'output_total')::bigint) AS tokens
  FROM usage_record WHERE project_id=a.project_id AND attempt_id=a.id
 ) u ON true
 WHERE a.executor='real' AND a.outcome IN ('passed','failed') AND a.subject_version=:version
 AND a.ended_at >= :start AND a.ended_at < :now AND CAST(:roles AS jsonb) ? s.stage_id
), grouped AS (
 SELECT 'cli' AS kind, role, risk, cli, NULL::text AS stage, count(*) AS sample,
 count(*) FILTER (WHERE outcome='passed') AS passed, 0::bigint AS near,
 jsonb_agg(jsonb_build_array(project_id,id,ended_at)
   ORDER BY ended_at DESC, project_id DESC, id DESC) AS evidence
 FROM base GROUP BY role,risk,cli
 UNION ALL
 SELECT 'tier', role, risk, NULL, NULL, count(*), count(*) FILTER (WHERE outcome='passed'), 0,
 jsonb_agg(jsonb_build_array(project_id,id,ended_at) ORDER BY ended_at DESC, project_id DESC, id DESC)
 FROM base GROUP BY role,risk
 UNION ALL
 SELECT 'tokens', role, risk, NULL, stage, count(*), count(*) FILTER (WHERE outcome='passed'),
 count(*) FILTER (WHERE tokens * 100 >= token_limit * 95),
 jsonb_agg(jsonb_build_array(project_id,id,ended_at) ORDER BY ended_at DESC, project_id DESC, id DESC)
 FROM base WHERE complete AND token_limit IS NOT NULL GROUP BY role,risk,stage
) SELECT * FROM grouped
"""


def candidates(
    conn: Connection, bundle: Bundle, now: datetime, *, loaded_version: LoadedVersion | None = None
) -> tuple[Candidate, ...]:
    version = agent_versions.effective(conn, bundle)
    loaded = loaded_version or (
        materialize(bundle) if version == bundle.version else agent_versions.load(conn, version)
    )
    if version == bundle.version:
        active = bundle
    else:
        content = conn.scalar(select(t.agent_snapshot.c.content).where(t.agent_snapshot.c.version == version))
        active = Bundle.model_validate(content)
    registry = loaded.registry
    assert registry.route_rules is not None
    stages = {k: s for k, s in registry.stages.items() if s.kind == "llm" and s.role is not None}
    roles = {k: s.role for k, s in stages.items()}
    limits = {
        k: s.budget.max_tokens for k, s in stages.items() if s.budget and s.budget.max_tokens is not None
    }
    rows = conn.execute(
        text(_QUERY),
        {
            "roles": json.dumps(roles),
            "limits": json.dumps(limits),
            "version": version,
            "start": now - timedelta(days=30),
            "now": now,
        },
    ).all()
    result = []
    for role, rule in sorted(registry.route_rules.roles.items()):
        result.extend(_cli(role, rule.cli, [r for r in rows if r.kind == "cli"]))
        if rule.tier == "cheap":
            result.extend(_tier(role, [r for r in rows if r.kind == "tier"]))
    for stage, limit in sorted(limits.items()):
        caps = [
            w.budget.max_tokens
            for w in registry.workflows.values()
            if w.budget
            and w.budget.max_tokens is not None
            and stage in (*w.planning, *w.after_plan, *w.design.stages, *w.per_task, *w.final.stages)
        ]
        result.extend(
            _tokens(
                roles[stage],
                stage,
                limit,
                min(caps) if caps else None,
                [r for r in rows if r.kind == "tokens"],
            )
        )
    valid = []
    for candidate in result:
        try:
            _, changes = suggestion_changes(candidate, loaded)
            apply_changes(active, changes)
        except (AgentVersionError, ValueError, TypeError):
            continue
        valid.append(candidate)
    return tuple(valid)


class StatisticsVersionError(AgentVersionError):
    def __init__(self, code: str, version: str) -> None:
        super().__init__(code)
        self.version = version


def refresh(engine: Engine, installed_version: str, now: datetime | None = None) -> int:
    """Lưu đề xuất thống kê khi mẫu có đủ bằng chứng mới."""
    with engine.connect() as conn:
        version = pointer.active_version(conn) or installed_version
        snapshot = conn.execute(select(t.agent_snapshot).where(t.agent_snapshot.c.version == version)).first()
    try:
        if snapshot is None:
            raise AgentVersionError("snapshot_missing")
        loaded = agent_versions.load(snapshot)
    except AgentVersionError as error:
        raise StatisticsVersionError(error.code, version) from None
    bundle = Bundle.model_validate(snapshot.content)
    with engine.begin() as conn:
        active = pointer.lock_latest(conn)
        if (active.subject_version if active else installed_version) != version:
            return 0
        pending = []
        for candidate in candidates(conn, bundle, now or datetime.now(UTC), loaded_version=loaded):
            key = [candidate.role, candidate.item, candidate.stage_id, candidate.change["value"]]
            pending.append((hashlib.sha256(canonical_json(key)).hexdigest(), candidate))
        changed = 0
        for fingerprint, candidate in sorted(pending, key=lambda pair: pair[0]):
            inserted = conn.execute(
                insert(t.agent_proposal)
                .values(
                    id=uuid.uuid4().hex,
                    project_id=None,
                    role=candidate.role,
                    item=candidate.item,
                    stage_id=candidate.stage_id,
                    change=candidate.change,
                    reason="",
                    subject_version=version,
                    fingerprint=fingerprint,
                    state="open",
                )
                .on_conflict_do_nothing(
                    index_elements=["fingerprint"], index_where=t.agent_proposal.c.project_id.is_(None)
                )
                .returning(t.agent_proposal.c.id)
            ).scalar_one_or_none()
            row = conn.execute(
                select(t.agent_proposal)
                .where(t.agent_proposal.c.project_id.is_(None), t.agent_proposal.c.fingerprint == fingerprint)
                .with_for_update()
            ).one()
            if row.state in ("drafted", "rejected"):
                continue
            stale = row.state == "stale"
            if inserted is None and not stale:
                evidence = (
                    evidence_query().where(t.agent_proposal_evidence.c.proposal_id == row.id).subquery()
                )
                newest = conn.scalar(select(func.max(evidence.c.time)))
                newer = (
                    conn.scalar(
                        select(func.count())
                        .select_from(t.attempt)
                        .where(
                            t.attempt.c.subject_version == version,
                            t.attempt.c.ended_at > newest,
                            tuple_(t.attempt.c.project_id, t.attempt.c.id).in_(candidate.evidence),
                        )
                    )
                    if newest is not None
                    else len(candidate.evidence)
                )
                if newer is None or newer < 10:
                    continue
            if stale:
                conn.execute(
                    delete(t.agent_proposal_evidence).where(t.agent_proposal_evidence.c.proposal_id == row.id)
                )
            for project_id, source_id in candidate.evidence:
                conn.execute(
                    insert(t.agent_proposal_evidence)
                    .values(
                        proposal_id=row.id,
                        project_id=project_id,
                        kind="statistics",
                        source_id=source_id,
                        source_digest=version,
                    )
                    .on_conflict_do_nothing()
                )
            if inserted is None:
                conn.execute(
                    update(t.agent_proposal)
                    .where(t.agent_proposal.c.id == row.id)
                    .values(
                        state="open" if stale else row.state,
                        subject_version=version,
                        change=candidate.change,
                        revision=row.revision + 1,
                        updated_at=func.now(),
                    )
                )
            changed += 1
        return changed
