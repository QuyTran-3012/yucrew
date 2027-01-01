"""Chạy sao lưu và retention theo lịch địa phương."""

import logging
import os
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import select

from aegisflow.admin.backup_jobs import (
    checked_inventory,
    current_inventory,
    execute,
    record_backup_success,
    run_backup,
    set_busy,
    write_backup_report,
)
from aegisflow.db.engine import make_engine
from aegisflow.db.tables import system_status
from aegisflow.ops import store

_LOG = logging.getLogger(__name__)
_JOBS = (("backup", 3), ("retention", 4))
_POLL_INTERVAL_SECONDS = 1
# Đọc danh sách và ước dung lượng phải quét mọi blob, nên không làm ở mỗi lần dò lệnh.
_REPORT_INTERVAL_SECONDS = 30


def run_due(state: Path, now: datetime, run: Callable[[str], bool]) -> None:
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    for job, hour in _JOBS:
        scheduled = now.replace(hour=hour, minute=15, second=0, microsecond=0)
        if now < scheduled:
            scheduled -= timedelta(days=1)
        try:
            marker = state / job
            day = scheduled.date().isoformat()
            if marker.exists() and marker.read_text().strip() >= day:
                continue
            temporary = state / (job + ".tmp")
            temporary.write_text(day + "\n")
            os.replace(temporary, marker)
            if not run(job):
                _LOG.error("timer_%s_failed", job)
        except Exception:
            _LOG.error("timer_%s_failed", job)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    secret = Path(os.environ["YUCREW_DATABASE_URL_FILE"])
    os.environ["YUCREW_DATABASE_URL"] = secret.read_text().strip()
    state = Path(os.environ["YUCREW_DATA_DIR"]) / "timer"
    backup = os.environ["YUCREW_BACKUP_DIR"]
    engine = make_engine(os.environ["YUCREW_DATABASE_URL"])

    def run(job: str) -> bool:
        if job == "backup":
            try:
                try:
                    _, free, estimate = current_inventory(Path(backup), engine)
                except Exception:
                    free = estimate = None
                    _LOG.error("timer_status_read_failed")
                try:
                    set_busy(engine, datetime.now(UTC), True)
                except Exception:
                    _LOG.error("timer_status_update_failed")
                try:
                    code, output = run_backup(Path(backup), estimate, free)
                    if code is None:
                        try:
                            with engine.connect() as conn:
                                row = conn.execute(select(system_status)).mappings().one_or_none()
                            previous = ((row["report"].get("backup") if row else None) or {}).get(
                                "backups", []
                            )
                            entries, free, estimate = current_inventory(Path(backup), engine, previous)
                            record_backup_success(entries, output, datetime.now(UTC))
                            write_backup_report(engine, entries, free, estimate, datetime.now(UTC), busy=True)
                        except Exception:
                            _LOG.error("timer_status_update_failed")
                    return code is None
                finally:
                    try:
                        set_busy(engine, datetime.now(UTC), False)
                    except Exception:
                        _LOG.error("timer_status_update_failed")
            except Exception:
                _LOG.error("timer_backup_failed")
                return False
        args = (sys.executable, "-m", "aegisflow.admin.cli", job)
        try:
            return (
                subprocess.run(
                    args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False
                ).returncode
                == 0
            )
        except OSError:
            return False

    try:
        try:
            with engine.begin() as conn:
                store.fail_interrupted_timer(conn, datetime.now(UTC))
                row = conn.execute(select(system_status)).mappings().one_or_none()
                if row is not None and isinstance(row["report"].get("backup"), dict):
                    backup_state = dict(row["report"]["backup"])
                    backup_state["busy"] = False
                    backup_state["seenAt"] = datetime.now(UTC).isoformat()
                    store.write_backup_status(conn, backup_state, datetime.now(UTC))
        except Exception:
            _LOG.error("timer_start_recovery_failed")
        pending_completion = None
        next_report = 0.0
        while True:
            now = datetime.now(UTC)
            if pending_completion is not None:
                try:
                    with engine.begin() as conn:
                        store.finish(conn, *pending_completion, datetime.now(UTC))
                    pending_completion = None
                except Exception:
                    _LOG.error("timer_command_finish_failed")
            if time.monotonic() >= next_report:
                next_report = time.monotonic() + _REPORT_INTERVAL_SECONDS
                try:
                    with engine.connect() as conn:
                        row = conn.execute(select(system_status)).mappings().one_or_none()
                    previous = ((row["report"].get("backup") if row else None) or {}).get("backups", [])
                    entries, free, estimate = current_inventory(Path(backup), engine, previous)
                    write_backup_report(engine, entries, free, estimate, now)
                except Exception:
                    _LOG.error("timer_status_update_failed")
            try:
                run_due(state, now.astimezone(), run)
            except Exception:
                _LOG.error("timer_schedule_failed")
            try:
                with engine.begin() as conn:
                    command = store.take_timer_command(conn, datetime.now(UTC))
            except Exception:
                command = None
                _LOG.error("timer_command_read_failed")
            if command is not None:
                entries = []
                free = estimate = None
                try:
                    with engine.begin() as conn:
                        row = conn.execute(select(system_status)).mappings().one_or_none()
                    previous = ((row["report"].get("backup") if row else None) or {}).get("backups", [])
                    entries, free, estimate = current_inventory(Path(backup), engine, previous)
                    write_backup_report(engine, entries, free, estimate, datetime.now(UTC), busy=True)
                except Exception:
                    _LOG.error("timer_status_update_failed")
                try:
                    if command["action"] == "backup_check":
                        code, entries = checked_inventory(Path(backup), entries, datetime.now(UTC))
                        output = {"checked": len(entries)}
                        write_backup_report(engine, entries, free, estimate, datetime.now(UTC), busy=True)
                    else:
                        code, output = execute(command["action"], Path(backup), engine)
                        if command["action"] == "backup" and code is None:
                            entries, free, estimate = current_inventory(Path(backup), engine, entries)
                            record_backup_success(entries, output, datetime.now(UTC))
                            write_backup_report(engine, entries, free, estimate, datetime.now(UTC), busy=True)
                except Exception:
                    code, output = "backup_failed", None
                    _LOG.error("timer_command_failed")
                try:
                    with engine.begin() as conn:
                        store.finish(
                            conn, command["id"], "failed" if code else "done", code, output, datetime.now(UTC)
                        )
                except Exception:
                    _LOG.error("timer_command_finish_failed")
                    pending_completion = (command["id"], "failed" if code else "done", code, output)
                try:
                    entries, free, estimate = current_inventory(Path(backup), engine, entries)
                    write_backup_report(engine, entries, free, estimate, datetime.now(UTC), busy=False)
                except Exception:
                    _LOG.error("timer_status_update_failed")
                    try:
                        set_busy(engine, datetime.now(UTC), False)
                    except Exception:
                        _LOG.error("timer_status_update_failed")
            time.sleep(_POLL_INTERVAL_SECONDS)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
