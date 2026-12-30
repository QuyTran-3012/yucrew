"""Chạy sao lưu và retention theo lịch địa phương."""

import logging
import os
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

_LOG = logging.getLogger(__name__)
_JOBS = (("backup", 3), ("retention", 4))


def run_due(state: Path, now: datetime, run: Callable[[str], bool]) -> None:
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    for job, hour in _JOBS:
        scheduled = now.replace(hour=hour, minute=15, second=0, microsecond=0)
        if now < scheduled:
            scheduled -= timedelta(days=1)
        marker = state / job
        day = scheduled.date().isoformat()
        if marker.exists() and marker.read_text().strip() >= day:
            continue
        temporary = state / (job + ".tmp")
        temporary.write_text(day + "\n")
        os.replace(temporary, marker)
        if not run(job):
            _LOG.error("timer_%s_failed", job)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    secret = Path(os.environ["YUCREW_DATABASE_URL_FILE"])
    os.environ["YUCREW_DATABASE_URL"] = secret.read_text().strip()
    state = Path(os.environ["YUCREW_DATA_DIR"]) / "timer"
    backup = os.environ["YUCREW_BACKUP_DIR"]

    def run(job: str) -> bool:
        args = (sys.executable, "-m", "aegisflow.admin.cli", job)
        if job == "backup":
            args += ("--target", backup)
        try:
            return (
                subprocess.run(
                    args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False
                ).returncode
                == 0
            )
        except OSError:
            return False

    while True:
        run_due(state, datetime.now().astimezone(), run)
        time.sleep(30)


if __name__ == "__main__":
    main()
