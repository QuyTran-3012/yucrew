"""Khởi chạy tiến trình ops."""

import logging
import os
import signal
from datetime import UTC, datetime
from pathlib import Path

from aegisflow.db.engine import make_engine
from aegisflow.ops.docker import Manager, OpsDocker
from aegisflow.ops.loop import Loop
from aegisflow.ops.storage import DataSizeCache, database_bytes
from aegisflow.settings import Settings


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    environ = dict(os.environ)
    if path := environ.get("YUCREW_DATABASE_URL_FILE"):
        environ["YUCREW_DATABASE_URL"] = Path(path).read_text().strip()
    settings = Settings.from_env(environ)
    install = os.environ.get("YUCREW_INSTALL")
    if not install:
        raise ValueError("YUCREW_INSTALL required")
    engine = make_engine(settings.database_url)
    loop = Loop(
        engine,
        Manager(OpsDocker(install), os.environ.get("YUCREW_CERTIFY_IMAGE")),
        lambda: datetime.now(UTC),
        sizes=DataSizeCache(settings.data_dir, lambda: database_bytes(engine)),
        install_id=install,
    )

    def stop(_signum: int, _frame: object) -> None:
        loop.stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        return loop.run()
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
