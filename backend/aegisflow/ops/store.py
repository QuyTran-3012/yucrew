"""Giao dịch lưu báo cáo và hàng đợi của ops."""

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, and_, delete, insert, not_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from aegisflow.db.tables import runtime_probe, runtime_profile, system_command, system_status, ui_baseline
from aegisflow.quality.checks_config import load_checks
from aegisflow.quality.errors import ReportRejected

WORKER_LOCK = 0x41454749534F5053


def tools(db: Connection) -> list[dict[str, Any]]:
    results: dict[str, dict[str, Any]] = {
        name: {"id": name, "version": None, "state": "missing"}
        for name in ("codex", "claude", "gitleaks", "semgrep", "browser")
    }
    try:
        checks = load_checks(Path(__file__).resolve().parents[3])
    except ReportRejected:
        checks = None
    if checks is not None:
        for name in ("gitleaks", "semgrep"):
            results[name] = {"id": name, "version": getattr(checks, name).version, "state": "ready"}
    rows = db.execute(
        select(
            runtime_profile.c.cli,
            runtime_profile.c.cli_version,
            runtime_profile.c.status,
            runtime_probe.c.path_found,
            runtime_probe.c.version,
        )
        .outerjoin(runtime_probe, runtime_probe.c.profile_id == runtime_profile.c.id)
        .order_by(
            runtime_probe.c.checked_at.desc().nullslast(), runtime_profile.c.certified_at.desc().nullslast()
        )
    ).all()
    seen: set[str] = set()
    for cli, pinned, status, found, version in rows:
        if cli not in results or cli in seen:
            continue
        seen.add(cli)
        state = (
            "missing"
            if not found
            else "ready"
            if version == pinned and status in ("enabled", "certified")
            else "outdated"
        )
        results[cli] = {"id": cli, "version": version, "state": state}
    environment = db.scalar(
        select(ui_baseline.c.environment).order_by(ui_baseline.c.created_at.desc()).limit(1)
    )
    if isinstance(environment, dict) and isinstance(environment.get("browser_version"), str):
        results["browser"] = {"id": "browser", "version": environment["browser_version"], "state": "ready"}
    return list(results.values())


def try_worker_lock(db: Connection) -> bool:
    return bool(db.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": WORKER_LOCK}))


def _stable(value: Any) -> Any:
    if isinstance(value, dict):
        stable = {
            k: _stable(v) for k, v in value.items() if k not in {"cpuPercent", "memoryBytes", "checkedAt"}
        }
        if isinstance(value.get("backup"), dict):
            backup = dict(stable["backup"])
            for key in ("freeBytes", "estimateBytes", "seenAt", "busy"):
                backup.pop(key, None)
            stable["backup"] = backup
        return stable
    if isinstance(value, list):
        return [_stable(v) for v in value]
    return value


def write_status(db: Connection, report: dict[str, Any], now: datetime) -> int:
    db.execute(
        pg_insert(system_status)
        .values(singleton=True, report=report, checked_at=now, revision=1)
        .on_conflict_do_nothing()
    )
    row = db.execute(select(system_status).with_for_update()).mappings().one()
    report = dict(report)
    if "backup" not in report and "backup" in row["report"]:
        report["backup"] = row["report"]["backup"]
    revision = row["revision"] + int(_stable(row["report"]) != _stable(report))
    db.execute(update(system_status).values(report=report, checked_at=now, revision=revision))
    return revision


def write_backup_status(db: Connection, backup: dict[str, Any], now: datetime) -> int:
    """Update only the timer-owned backup key; manager checked_at remains its heartbeat."""
    db.execute(
        pg_insert(system_status)
        .values(singleton=True, report={"backup": backup}, checked_at=now, revision=1)
        .on_conflict_do_nothing()
    )
    row = db.execute(select(system_status).with_for_update()).mappings().one()
    report = dict(row["report"])
    previous = report.get("backup")
    report["backup"] = backup

    def list_identity(value: Any) -> Any:
        if not isinstance(value, list):
            return value
        return [
            {key: item for key, item in entry.items() if key not in {"createdAt", "checkedAt", "sizeBytes"}}
            if isinstance(entry, dict)
            else entry
            for entry in value
        ]

    list_changed = not isinstance(previous, dict) or list_identity(previous.get("backups")) != list_identity(
        backup.get("backups")
    )
    revision = row["revision"] + int(list_changed)
    db.execute(update(system_status).values(report=report, revision=revision))
    return revision


def ask(
    db: Connection,
    id: str,
    action: str,
    service: str | None,
    mode: str | None,
    input: dict[str, Any],
    idempotency_key: str,
    asked_by: str,
    now: datetime,
) -> None:
    db.execute(
        insert(system_command).values(
            id=id,
            action=action,
            service=service,
            mode=mode,
            input=input,
            idempotency_key=idempotency_key,
            asked_by=asked_by,
            asked_at=now,
            state="waiting",
            revision=1,
        )
    )


def worker_waiting(db: Connection) -> bool:
    return bool(
        db.scalar(
            select(
                select(system_command.c.id)
                .where(
                    system_command.c.service == "worker",
                    system_command.c.action.in_(("restart", "stop")),
                    system_command.c.mode == "wait",
                    system_command.c.state.in_(("waiting", "running")),
                )
                .exists()
            )
        )
    )


def take_oldest(db: Connection, now: datetime, running_stages: int) -> Any:
    query = select(system_command).where(
        system_command.c.state == "waiting", system_command.c.action.not_in(("backup", "backup_check"))
    )
    certifying = (
        select(system_command.c.id)
        .where(system_command.c.action == "certify", system_command.c.state == "running")
        .exists()
    )
    query = query.where((system_command.c.action != "certify") | ~certifying)
    if running_stages:
        query = query.where(
            not_(
                and_(
                    system_command.c.service.is_not_distinct_from("worker"),
                    system_command.c.action.in_(("restart", "stop")),
                    system_command.c.mode.is_not_distinct_from("wait"),
                    system_command.c.asked_at >= now - timedelta(hours=6),
                )
            )
        )
    row = (
        db.execute(
            query.order_by(system_command.c.asked_at, system_command.c.id)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        .mappings()
        .first()
    )
    if row is None:
        return None
    waiting = row["service"] == "worker" and row["action"] in ("restart", "stop") and row["mode"] == "wait"
    if waiting and running_stages and now - row["asked_at"] <= timedelta(hours=6):
        return None
    anchor = row["wait_ended_at"] if waiting else row["asked_at"]
    if waiting and anchor is None and now - row["asked_at"] <= timedelta(hours=6):
        anchor = now
        db.execute(update(system_command).where(system_command.c.id == row["id"]).values(wait_ended_at=now))
    if (waiting and now - row["asked_at"] > timedelta(hours=6)) or (
        anchor is not None and now - anchor > timedelta(seconds=60)
    ):
        db.execute(
            update(system_command)
            .where(system_command.c.id == row["id"])
            .values(state="expired", code="expired", ended_at=now, revision=system_command.c.revision + 1)
        )
        return None
    db.execute(
        update(system_command)
        .where(system_command.c.id == row["id"])
        .values(state="running", started_at=now, revision=system_command.c.revision + 1)
    )
    return row


def take_timer_command(db: Connection, now: datetime) -> Any:
    """Claim one backup command; the timer is the only process with backup-folder access."""
    if (
        db.scalar(
            select(system_command.c.id)
            .where(
                system_command.c.action.in_(("backup", "backup_check")),
                system_command.c.state == "running",
            )
            .limit(1)
        )
        is not None
    ):
        return None
    row = (
        db.execute(
            select(system_command)
            .where(
                system_command.c.action.in_(("backup", "backup_check")),
                system_command.c.state == "waiting",
            )
            .order_by(system_command.c.asked_at, system_command.c.id)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        .mappings()
        .first()
    )
    if row is None:
        return None
    db.execute(
        update(system_command)
        .where(system_command.c.id == row["id"], system_command.c.state == "waiting")
        .values(state="running", started_at=now, revision=system_command.c.revision + 1)
    )
    return dict(row) | {"state": "running"}


def finish(
    db: Connection, id: str, state: str, code: str | None, output: dict[str, Any] | None, now: datetime
) -> None:
    if state not in ("done", "failed"):
        raise ValueError("invalid final state")
    db.execute(
        update(system_command)
        .where(system_command.c.id == id, system_command.c.state == "running")
        .values(state=state, code=code, output=output, ended_at=now, revision=system_command.c.revision + 1)
    )


def progress(db: Connection, id: str, done: int, total: int) -> None:
    if total <= 0 or done < 0 or done > total:
        raise ValueError("invalid progress")
    db.execute(
        update(system_command)
        .where(system_command.c.id == id, system_command.c.state == "running")
        .values(output={"progress": {"done": done, "total": total}})
    )


def fail_interrupted(db: Connection, now: datetime) -> None:
    db.execute(
        update(system_command)
        .where(
            system_command.c.state == "running",
            system_command.c.action.not_in(("backup", "backup_check")),
        )
        .values(state="failed", code="docker_error", ended_at=now, revision=system_command.c.revision + 1)
    )


def fail_interrupted_timer(db: Connection, now: datetime) -> None:
    db.execute(
        update(system_command)
        .where(
            system_command.c.state == "running",
            system_command.c.action.in_(("backup", "backup_check")),
        )
        .values(
            state="failed", code="timer_interrupted", ended_at=now, revision=system_command.c.revision + 1
        )
    )


def delete_old(db: Connection, now: datetime) -> None:
    db.execute(
        delete(system_command).where(
            system_command.c.ended_at.is_not(None),
            (
                (
                    system_command.c.action.in_(("logs", "cleanup_list"))
                    & (system_command.c.ended_at < now - timedelta(hours=1))
                )
                | (
                    ~system_command.c.action.in_(("logs", "cleanup_list"))
                    & (system_command.c.ended_at < now - timedelta(days=90))
                )
            ),
        )
    )
