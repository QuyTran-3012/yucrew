"""Khởi chạy API sau khi kiểm tra phiên bản schema."""

import os
import sys
from types import FrameType

import uvicorn
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from aegisflow.admin.backup import schema_head
from aegisflow.admin.cli import failed_settings
from aegisflow.api.app import create_app
from aegisflow.db.engine import make_engine
from aegisflow.effective_settings import mark_applied, run_revision
from aegisflow.settings import Settings


class Server(uvicorn.Server):
    def __init__(self, config: uvicorn.Config, app: FastAPI) -> None:
        super().__init__(config)
        self.app = app

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        self.app.state.event_hub.stopped.set()
        super().handle_exit(sig, frame)


def main() -> int:
    try:
        settings = Settings.from_env(os.environ)
    except ValueError as error:
        print(f"invalid_settings: {failed_settings(error)}", file=sys.stderr)
        return 1
    try:
        engine = make_engine(settings.database_url)
        with engine.connect() as conn:
            revisions = tuple(conn.scalars(text("SELECT version_num FROM alembic_version")))
        if revisions != (schema_head(),):
            print("schema_revision_mismatch", file=sys.stderr)
            engine.dispose()
            return 1
        with engine.begin() as conn:
            mark_applied(conn, "api", run_revision(conn))
        app = create_app(settings, engine)
        try:
            Server(
                uvicorn.Config(
                    app,
                    host=settings.bind_host,
                    port=settings.bind_port,
                    proxy_headers=False,
                    access_log=False,
                    timeout_graceful_shutdown=5,
                ),
                app,
            ).run()
        finally:
            engine.dispose()
    except SQLAlchemyError:
        print("database_unavailable", file=sys.stderr)
        return 1
    except Exception:
        print("startup_failed", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
