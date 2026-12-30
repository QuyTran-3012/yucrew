"""Đồng bộ tài liệu vận hành vào kho dùng chung."""

import hashlib
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import Connection, select, text, update
from sqlalchemy.dialects.postgresql import insert

from aegisflow.context.projection import mask_secrets
from aegisflow.contracts.base import Contract, canonical_json
from aegisflow.db import tables as t


class Draft(Contract):
    kind: str
    project_id: str | None
    source_id: str
    part: int
    title: str
    body: str
    tags: tuple[str, ...]
    source_at: datetime


def _hash(value: object) -> str:
    return hashlib.sha256(canonical_json(value)).hexdigest()


def _mask(value: str) -> str:
    return mask_secrets(value.encode()).decode("utf-8", "replace")


def _chunks(body: str) -> tuple[str, ...]:
    chunks: list[str] = []
    current = ""
    for paragraph in re.split(r"\n\s*\n", body.strip()):
        while len(paragraph) > 6000:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(paragraph[:6000])
            paragraph = paragraph[6000:]
        combined = current + ("\n\n" if current else "") + paragraph
        if len(combined) > 6000:
            chunks.append(current)
            current = paragraph
        else:
            current = combined
    if current:
        chunks.append(current)
    return tuple(chunks)


def documents(root: Path) -> tuple[Draft, ...]:
    result: list[Draft] = []
    folder = root / "docs" / "operations"
    for path in sorted(folder.glob("*.md")):
        if path.is_symlink() or re.match(r"(?:[km][0-9]+-|runner-baseline)", path.name):
            continue
        stat = path.stat()
        if stat.st_size > 1024 * 1024 or not path.is_file():
            continue
        # Che cả trang trước khi chia đoạn, để secret nằm đúng chỗ cắt không lọt qua.
        content = _mask(path.read_text(encoding="utf-8"))
        title_match = re.search(r"^#\s+(.+)$", content, re.M)
        page_title = title_match.group(1).strip() if title_match else path.stem
        sections = re.split(r"^##\s+(.+?)\s*$", content, flags=re.M)
        pieces = [(page_title, sections[0])]
        pieces.extend((f"{page_title}: {sections[i]}", sections[i + 1]) for i in range(1, len(sections), 2))
        part = 0
        for section_title, body in pieces:
            for chunk in _chunks(body):
                result.append(
                    Draft(
                        kind="document",
                        project_id=None,
                        source_id=path.relative_to(root).as_posix(),
                        part=part,
                        title=section_title,
                        body=chunk,
                        tags=(),
                        source_at=datetime.fromtimestamp(stat.st_mtime, UTC),
                    )
                )
                part += 1
    return tuple(result)


def sync(conn: Connection, kind: str, drafts: tuple[Draft, ...], now: datetime) -> tuple[int, int] | None:
    """None: worker khác đang đồng bộ, lượt này bỏ qua chứ không chờ."""
    if any(d.kind != kind for d in drafts):
        raise ValueError("kind mismatch")
    if not conn.scalar(text("SELECT pg_try_advisory_xact_lock(70421005)")):
        return None
    grouped: dict[tuple[str | None, str], list[Draft]] = {}
    for draft in drafts:
        grouped.setdefault((draft.project_id, draft.source_id), []).append(draft)
    rows = []
    for (project_id, source_id), group in grouped.items():
        group.sort(key=lambda d: d.part)
        contents = [
            dict(part=d.part, title=_mask(d.title), body=_mask(d.body), tags=list(d.tags)) for d in group
        ]
        version = _hash(contents)[:16]
        for draft, content in zip(group, contents, strict=True):
            digest = _hash({k: content[k] for k in ("title", "body", "tags")})
            ident = _hash([project_id, kind, source_id, draft.part, version])
            rows.append(
                dict(
                    id=ident,
                    kind=kind,
                    project_id=project_id,
                    source_id=source_id,
                    part=draft.part,
                    version=version,
                    digest=digest,
                    title=content["title"],
                    body=content["body"],
                    tags=content["tags"],
                    source_at=draft.source_at,
                )
            )
    ids = [row["id"] for row in rows]
    live = conn.execute(
        select(t.ask_library.c.id, t.ask_library.c.withdrawn_at).where(t.ask_library.c.kind == kind)
    ).all()
    existing = {row.id: row.withdrawn_at for row in live}
    added = 0
    for row in rows:
        if row["id"] not in existing:
            conn.execute(insert(t.ask_library).values(**row))
            added += 1
        elif existing[row["id"]] is not None:
            conn.execute(
                update(t.ask_library).where(t.ask_library.c.id == row["id"]).values(withdrawn_at=None)
            )
    stale = [row.id for row in live if row.withdrawn_at is None and row.id not in ids]
    if stale:
        conn.execute(update(t.ask_library).where(t.ask_library.c.id.in_(stale)).values(withdrawn_at=now))
    return added, len(stale)


# Chỉ giữ dữ liệu đã kết thúc trong cửa sổ này.
RECORD_DAYS = 180


def _record(kind: str, project: str | None, source: str, title: str, body: str, at: datetime) -> Draft:
    return Draft(
        kind=kind, project_id=project, source_id=source, part=0, title=title, body=body, tags=(), source_at=at
    )


def incidents(conn: Connection, now: datetime) -> tuple[Draft, ...]:
    cutoff = now - timedelta(days=RECORD_DAYS)
    descriptions = {
        "unclaimed_run": "A stage run was not claimed.",
        "usage_pending": "Usage settlement was pending.",
        "budget_global": "The global budget reached its alert threshold.",
        "disk_low": "Disk space was low.",
        "worker_lost": "The worker was unavailable.",
        "cli_quota": "A CLI quota was exhausted.",
        "cli_auth": "A CLI required authentication.",
    }
    rows = conn.execute(
        text("""
        SELECT i.*, s.project_id AS run_project, p.project_id AS usage_project
        FROM incident i
        LEFT JOIN (SELECT id, min(project_id) AS project_id FROM stage_run
                   GROUP BY id HAVING count(*) = 1) s
          ON i.kind = 'unclaimed_run' AND s.id = i.subject
        LEFT JOIN reservation p ON i.kind = 'usage_pending'
          AND p.project_id = split_part(i.subject, ':', 1)
          AND p.id = split_part(i.subject, ':', 2)
        WHERE i.closed_at >= :cutoff AND i.closed_at <= :now
    """),
        {"cutoff": cutoff, "now": now},
    )
    result = []
    for row in rows:
        project = row.run_project if row.kind == "unclaimed_run" else row.usage_project
        what = descriptions.get(row.kind, "An incident occurred.")
        body = (
            f"{what} Kind: {row.kind}. "
            f"Opened {row.opened_at.isoformat()}; closed {row.closed_at.isoformat()}; "
            f"duration {int((row.closed_at - row.opened_at).total_seconds())} seconds."
        )
        result.append(_record("incident", project, row.id, f"Closed incident: {what}", body, row.closed_at))
    failures = conn.execute(
        text("""
        SELECT f.id, f.project_id, f.stage_id,
               coalesce((SELECT a.error_kind FROM attempt a WHERE a.project_id=f.project_id
                AND a.stage_run_id=f.id ORDER BY a.generation DESC LIMIT 1), f.reason) AS reason,
               r.key, f.queued_at,
               (SELECT count(*) FROM stage_run n WHERE n.project_id=f.project_id
                AND n.request_id=f.request_id AND n.stage_id=f.stage_id AND n.scope=f.scope
                AND n.task_id IS NOT DISTINCT FROM f.task_id AND n.seq BETWEEN f.seq AND success.seq) AS runs
        FROM stage_run f JOIN request r ON r.project_id=f.project_id AND r.id=f.request_id
        JOIN LATERAL (SELECT s.seq FROM stage_run s WHERE s.project_id=f.project_id
          AND s.request_id=f.request_id AND s.stage_id=f.stage_id AND s.scope=f.scope
          AND s.task_id IS NOT DISTINCT FROM f.task_id AND s.seq > f.seq
          AND s.status='succeeded' AND s.reason IS DISTINCT FROM 'superseded'
          ORDER BY s.seq LIMIT 1) success ON true
        WHERE f.status='failed' AND f.reason IS DISTINCT FROM 'superseded'
          AND f.queued_at >= :cutoff AND f.queued_at <= :now
    """),
        {"cutoff": cutoff, "now": now},
    )
    for row in failures:
        body = (
            f"Request {row.key}, stage {row.stage_id}, failed with reason {row.reason or 'unknown'}; "
            f"succeeded after {row.runs} runs."
        )
        result.append(
            _record(
                "incident",
                row.project_id,
                row.id,
                f"Solved failure: {row.stage_id}, {row.key}",
                body,
                row.queued_at,
            )
        )
    return tuple(result)


def decisions(conn: Connection, now: datetime) -> tuple[Draft, ...]:
    params = {"cutoff": now - timedelta(days=RECORD_DAYS), "now": now}
    rows = conn.execute(
        text("""
        SELECT d.id, d.project_id, d.code, d.cause, d.action, d.rule, d.at, r.key
        FROM manager_decision d JOIN request r ON r.project_id=d.project_id AND r.id=d.request_id
        LEFT JOIN stage_run s ON s.project_id=d.project_id AND s.id=d.stage_run_id
        WHERE d.at BETWEEN :cutoff AND :now
          AND (d.stage_run_id IS NULL OR s.reason IS DISTINCT FROM 'superseded')
    """),
        params,
    )
    result = [
        _record(
            "decision",
            r.project_id,
            r.id,
            f"Manager decision: {r.code}, {r.key}",
            f"Request {r.key}: decision {r.code}, cause {r.cause}, "
            f"action {r.action}, rule {r.rule or 'none'}.",
            r.at,
        )
        for r in rows
    ]
    rows = conn.execute(
        text("""
        SELECT a.id, a.project_id, a.gate, a.decision, a.comment, a.decided_at, r.key
        FROM approval a JOIN request r ON r.project_id=a.project_id AND r.id=a.request_id
        JOIN stage_run s ON s.project_id=a.project_id AND s.id=a.gate_run_id
        WHERE a.decided_at BETWEEN :cutoff AND :now AND s.reason IS DISTINCT FROM 'superseded'
    """),
        params,
    )
    for row in rows:
        comment = _mask(row.comment)[:500] if row.comment else "none"
        result.append(
            _record(
                "decision",
                row.project_id,
                row.id,
                f"Owner decision: {row.gate} {row.decision}, {row.key}",
                f"Request {row.key}: gate {row.gate}, decision {row.decision}, comment {comment}.",
                row.decided_at,
            )
        )
    return tuple(result)


def agent_changes(conn: Connection, now: datetime) -> tuple[Draft, ...]:
    from aegisflow.api.agent_registry import _settings
    from aegisflow.context.agent_versions import load

    pointers = conn.execute(select(t.evaluation_version).order_by(t.evaluation_version.c.revision)).all()
    snapshots = {row.version: row for row in conn.execute(select(t.agent_snapshot))}
    result = []
    previous = None
    for row in pointers:
        current = None
        if row.snapshot_version:
            try:
                current = load(snapshots.get(row.snapshot_version))
            except Exception:
                pass
        if row.snapshot_version and now - timedelta(days=RECORD_DAYS) <= row.created_at <= now:
            parts = [f"Revision {row.revision}: {row.action}. Reason: {_mask(row.reason)[:500]}."]
            if current is None:
                parts.append("Snapshot could not be loaded.")
            elif previous is not None:
                for stage in sorted(set(current.registry.stages) & set(previous.registry.stages)):
                    try:
                        old, new = _settings(previous, stage), _settings(current, stage)
                    except (KeyError, AssertionError):
                        continue
                    changes = []
                    if old.prompt != new.prompt:
                        changes.append("prompt changed")
                    for label, a, b in (
                        (
                            "skills",
                            tuple(s.id for s in old.skills if s.enabled),
                            tuple(s.id for s in new.skills if s.enabled),
                        ),
                        ("CLI order", old.cliOrder, new.cliOrder),
                        ("model level", old.modelTier, new.modelTier),
                        ("token limit", old.tokenLimit, new.tokenLimit),
                        ("minutes", old.minutes, new.minutes),
                    ):
                        if a != b:
                            changes.append(f"{label}: {a} to {b}")
                    if changes:
                        parts.append(f"Stage {stage}: " + "; ".join(changes) + ".")
            result.append(
                _record(
                    "agent_change", None, str(row.revision), "Agent change", " ".join(parts), row.created_at
                )
            )
        previous = current
    return tuple(result)
