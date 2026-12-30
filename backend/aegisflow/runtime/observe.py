"""Quan sát và đối soát tiến trình runtime ngoài giao dịch."""

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import Engine, exists, func, or_, select

from aegisflow.db import tables as t
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.orchestration.quota_outcome import record_refusal, stored_error
from aegisflow.orchestration.recovery import ExpiredLease, Observations, Probe, _release
from aegisflow.orchestration.registry import Registry
from aegisflow.runtime.controller import cleanup_run
from aegisflow.runtime.docker import Docker
from aegisflow.runtime.driver import driver_for
from aegisflow.runtime.gates import close_attempt
from aegisflow.runtime.process import terminate
from aegisflow.runtime.run_usage import read_run_usage, usage_records
from aegisflow.runtime.spool import SpoolConflict, SpoolCorrupt, replay
from aegisflow.usage.reserve import settle

log = logging.getLogger("aegisflow.runtime")


def book_usage(engine: Engine, data_dir: Path, registry: Registry, expired: ExpiredLease) -> None:
    """Ghi token của lượt mà worker chết trước khi kịp ghi. Lượt đã có bản ghi thì không cộng thêm."""
    key = (expired.project_id, expired.attempt_id)
    with engine.connect() as conn:
        row = conn.execute(
            select(
                t.runtime_attempt.c.container_name,
                t.runtime_profile.c.cli_version,
                t.runtime_profile.c.cli,
                t.stage_run.c.stage_id,
                t.stage_run.c.task_id,
                t.reservation.c.id.label("call"),
                t.reservation.c.status,
            )
            .join(t.runtime_profile, t.runtime_profile.c.id == t.runtime_attempt.c.profile_id)
            .join(
                t.reservation,
                (t.reservation.c.project_id == t.runtime_attempt.c.project_id)
                & (t.reservation.c.attempt_id == t.runtime_attempt.c.attempt_id),
            )
            .join(
                t.stage_run,
                (t.stage_run.c.project_id == t.runtime_attempt.c.project_id)
                & (t.stage_run.c.id == expired.run_id),
            )
            .where(t.runtime_attempt.c.project_id == key[0], t.runtime_attempt.c.attempt_id == key[1])
        ).one_or_none()
        booked = conn.scalar(
            select(func.count())
            .select_from(t.usage_record)
            .where(t.usage_record.c.project_id == key[0], t.usage_record.c.attempt_id == key[1])
        )
    if row is None or booked or row.status == "settled":
        return
    driver = driver_for(row.cli)
    usage = read_run_usage(
        data_dir.resolve() / "runtime" / row.container_name,
        adapter_version=driver.adapter_version(row.cli_version),
        driver=driver,
    )
    records = tuple(
        record.model_copy(
            update={
                "project_id": expired.project_id,
                "request_id": expired.request_id,
                "task_id": row.task_id,
                "stage_run_id": expired.run_id,
                "attempt_id": expired.attempt_id,
                "generation": expired.generation,
                "model": record.model or registry.stages[row.stage_id].model_tier,
                "cli": record.cli or driver.cli,
                "observed_at": record.observed_at or datetime.now(UTC),
            }
        )
        for record in usage_records(usage)
    )
    if records:
        with engine.begin() as conn:
            settle(conn, expired.project_id, row.call, records, final=usage.complete)


def replay_refusal(engine: Engine, data_dir: Path, expired: ExpiredLease) -> None:
    """Chỉ phát lại stdout đúng lượt; dữ liệu hỏng không chứng minh hết quota."""
    with engine.connect() as conn:
        if stored_error(conn, expired) is not None:
            return
        row = conn.execute(
            select(
                t.runtime_attempt.c.container_name,
                t.runtime_profile.c.cli,
                t.runtime_attempt.c.account_epoch,
            )
            .join(t.runtime_profile, t.runtime_profile.c.id == t.runtime_attempt.c.profile_id)
            .join(
                t.attempt,
                (t.attempt.c.project_id == t.runtime_attempt.c.project_id)
                & (t.attempt.c.id == t.runtime_attempt.c.attempt_id),
            )
            .where(
                t.runtime_attempt.c.project_id == expired.project_id,
                t.runtime_attempt.c.attempt_id == expired.attempt_id,
            )
        ).one_or_none()
    if row is None:
        return
    try:
        batch = replay(data_dir.resolve() / "runtime" / row.container_name / "state/run.spool", 0)
        if (
            batch.header.attempt_id != expired.attempt_id
            or batch.header.generation != expired.generation
            or batch.header.policy_epoch != row.account_epoch
        ):
            raise SpoolCorrupt("spool_identity")
        stdout = b"".join(frame.payload for frame in batch.frames if frame.kind == "stdout")
        refusal = driver_for(row.cli).refusal(stdout)
    except (OSError, SpoolCorrupt, SpoolConflict, ValueError):
        return
    record_refusal(engine, expired, refusal)


def runtime_probe(
    engine: Engine,
    docker: Docker | None,
    *,
    data_dir: Path | None = None,
    registry: Registry | None = None,
) -> Probe:
    def probe(expired: ExpiredLease) -> Observations:
        with engine.connect() as conn:
            row = conn.execute(
                select(t.runtime_attempt.c.closed_at, t.runtime_attempt.c.extinction).where(
                    t.runtime_attempt.c.project_id == expired.project_id,
                    t.runtime_attempt.c.attempt_id == expired.attempt_id,
                )
            ).one_or_none()
        if row is None:
            return Observations(process="stopped", external="clear")
        if row.closed_at is not None and row.extinction == "confirmed":
            if data_dir is not None:
                replay_refusal(engine, data_dir, expired)
            if data_dir is not None and registry is not None:
                book_usage(engine, data_dir, registry, expired)
            return Observations(process="stopped", external="clear")
        if docker is None:
            return Observations(process="unknown", external="clear")
        receipt = terminate(docker, expired.attempt_id, 20)
        if receipt.extinction == "confirmed" and data_dir is not None:
            cleanup_run(docker, expired.attempt_id, data_dir)
            replay_refusal(engine, data_dir, expired)
        if receipt.extinction == "confirmed" and data_dir is not None and registry is not None:
            # Trước khi đóng: chết giữa chừng thì vòng sau làm lại.
            try:
                book_usage(engine, data_dir, registry, expired)
            except Exception as error:
                log.warning("late_usage %s", type(error).__name__)
        with engine.begin() as conn:
            close_attempt(conn, expired.project_id, expired.attempt_id, receipt.extinction, receipt.exit_code)
        return Observations(
            process="stopped" if receipt.extinction == "confirmed" else "unknown", external="clear"
        )

    return probe


def retry_unknown(
    engine: Engine,
    docker: Docker | None,
    *,
    data_dir: Path | None = None,
    registry: Registry | None = None,
    policy: EnginePolicy | None = None,
    resolver=None,
) -> int:
    if docker is None:
        return 0

    def step(name: str):
        return exists().where(
            t.recovery_step.c.project_id == t.attempt.c.project_id,
            t.recovery_step.c.attempt_id == t.attempt.c.id,
            t.recovery_step.c.step == name,
        )

    with engine.connect() as conn:
        rows = conn.execute(
            select(t.attempt)
            .join(
                t.runtime_attempt,
                (t.runtime_attempt.c.project_id == t.attempt.c.project_id)
                & (t.runtime_attempt.c.attempt_id == t.attempt.c.id),
            )
            .where(
                t.runtime_attempt.c.closed_at.is_(None),
                # Lượt vừa kết thúc còn đang tự dọn; lượt đang phục hồi thì recover lo.
                t.attempt.c.ended_at < func.now() - timedelta(seconds=60),
                or_(step("decided"), ~step("fenced")),
            )
            .order_by(t.attempt.c.ended_at)
        ).all()
    from aegisflow.orchestration.claim import _REGISTRY
    from aegisflow.orchestration.recovery import prepare_release

    count = 0
    probe = runtime_probe(engine, docker, data_dir=data_dir, registry=registry)
    for row in rows:
        expired = ExpiredLease(
            project_id=row.project_id,
            request_id=row.request_id,
            run_id=row.stage_run_id,
            attempt_id=row.id,
            generation=row.generation,
        )
        if probe(expired).process == "stopped":
            prepared = prepare_release(
                engine, row.project_id, row.request_id, registry or _REGISTRY, policy, resolver
            )
            with engine.begin() as conn:
                _release(
                    conn, row.project_id, row.request_id, prepared=prepared, policy=policy or EnginePolicy()
                )
            count += 1
        else:
            break  # Docker không trả lời thì các lượt sau cũng vậy, chờ vòng tới
    return count
