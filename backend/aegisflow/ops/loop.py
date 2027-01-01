"""Vòng xử lý độc lập của trình quản lý hệ thống."""

import logging
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import Engine, func, select, text

from aegisflow.admin.runtime import certify_report
from aegisflow.db.tables import stage_run
from aegisflow.ops import store
from aegisflow.ops.docker import ManagerError
from aegisflow.ops.storage import DataSizeCache

log = logging.getLogger(__name__)


class Loop:
    def __init__(
        self,
        engine: Engine,
        manager: Any,
        clock: Callable[[], datetime],
        *,
        sizes: DataSizeCache | None = None,
        install_id: str = "default",
    ):
        self.engine, self.manager, self.clock = engine, manager, clock
        self.sizes = sizes
        self.install_id = install_id
        self.started = False
        self.status_at: datetime | None = None
        self.deleted_at: datetime | None = None
        self.stopping = False
        self.executor: ThreadPoolExecutor | None = None
        self.pending: tuple[Any, Future[Any]] | None = None
        self.certify_executor: ThreadPoolExecutor | None = None
        self.certifying: tuple[Any, Future[Any]] | None = None

    def _status(self, now: datetime) -> bool:
        try:
            report = self.manager.status()
        except Exception:
            log.warning("status docker_error")
            return False
        if self.sizes is not None:
            storage = report.setdefault("storage", {"imagesBytes": None, "cleanableBytes": None})
            storage["dataBytes"] = self.sizes.get(time.monotonic())
        report["install"] = {
            "kind": "compose" if any(s["state"] != "missing" for s in report["services"]) else "host",
            "canManage": any(s["state"] != "missing" for s in report["services"]),
        }
        with self.engine.begin() as conn:
            report["tools"] = store.tools(conn)
            store.write_status(conn, report, now)
        return True

    def tick(self) -> None:
        now = self.clock()
        if not self.started:
            with self.engine.begin() as conn:
                store.fail_interrupted(conn, now)
            self.started = True
        if self.status_at is None or now - self.status_at >= timedelta(seconds=5):
            self.status_at = now
            self._status(now)
        if self.deleted_at is None or now - self.deleted_at >= timedelta(hours=1):
            with self.engine.begin() as conn:
                store.delete_old(conn, now)
            self.deleted_at = now
        if self.pending is not None:
            command, future = self.pending
            if not future.done():
                return
            code, output = future.result()
            self._finish(command, code, output)
            self.pending = None
        if self.certifying is not None:
            command, future = self.certifying
            if future.done():
                code, output = future.result()
                self._finish(command, code, output)
                self.certifying = None
        with self.engine.begin() as conn:
            if not store.try_worker_lock(conn):
                return
            count = conn.scalar(
                select(func.count()).select_from(stage_run).where(stage_run.c.status == "running")
            )
            command = store.take_oldest(conn, now, count or 0)
        if command is None:
            return
        if command["action"] == "certify":
            if self.certify_executor is None:
                self.certify_executor = ThreadPoolExecutor(max_workers=1)
            self.certifying = (command, self.certify_executor.submit(self._execute, command))
            return
        if self.executor is not None:
            self.pending = (command, self.executor.submit(self._execute, command))
        else:
            code, output = self._execute(command)
            self._finish(command, code, output)

    def _execute(self, command: Any) -> tuple[str | None, Any]:
        output = None
        code = None
        try:
            action = command["action"]
            if action == "check":
                if not self._status(self.clock()):
                    raise ManagerError("docker_error")
            elif action in ("restart", "stop", "start"):
                self.manager.service_action(command["service"], action)
            elif action == "logs":
                output = self.manager.logs(command["service"], command["input"]["lines"])
            elif action == "cleanup_list":
                output = self.manager.cleanup_list()
            elif action == "cleanup":
                output = self.manager.cleanup(command["input"]["digest"], tuple(command["input"]["ids"]))
            elif action == "certify":

                def update_progress(done: int, total: int) -> None:
                    with self.engine.begin() as conn:
                        store.progress(conn, command["id"], done, total)

                output = self.manager.certify(command["input"]["cli"], update_progress)
                if output.get("exitCode") != 0:
                    code = "certification_failed"
                else:
                    certify_report(self.engine, output["report"])
            else:
                raise ManagerError("not_supported")
        except Exception as exc:
            code = (
                str(exc)
                if isinstance(exc, ManagerError)
                and str(exc)
                in {
                    "not_supported",
                    "cleanup_changed",
                    "docker_error",
                    "certify_image_missing",
                    "certification_failed",
                    "certification_stopped",
                }
                else "docker_error"
            )
            log.warning("command %s", code)
        return code, output

    def _finish(self, command: Any, code: str | None, output: Any) -> None:
        with self.engine.begin() as conn:
            store.finish(conn, command["id"], "failed" if code else "done", code, output, self.clock())
        if command["action"] in ("restart", "stop", "start", "certify") or (
            command["action"] == "cleanup" and output and output.get("removed")
        ):
            self._status(self.clock())
            self.status_at = self.clock()

    def run(self) -> int:
        with self.engine.connect() as connection:
            lock = connection.execution_options(isolation_level="AUTOCOMMIT")
            acquired = lock.scalar(
                text("SELECT pg_try_advisory_lock(hashtext('aegisflow.system.ops'), hashtext(:install))"),
                {"install": self.install_id},
            )
            if not acquired:
                log.info("ops already running")
                return 0
            self.executor = ThreadPoolExecutor(max_workers=1)
            errors_at: float | None = None
            result = 0
            try:
                self.manager.cleanup_certifications()
                while not self.stopping:
                    try:
                        lock.execute(text("SELECT 1"))
                    except Exception as exc:
                        log.warning("lock %s", type(exc).__name__)
                        result = 1
                        break
                    try:
                        self.tick()
                        errors_at = None
                    except Exception as exc:
                        log.warning("tick %s", type(exc).__name__)
                        if errors_at is None:
                            errors_at = time.monotonic()
                        elif time.monotonic() - errors_at >= 60:
                            result = 1
                            break
                    if not self.stopping:
                        time.sleep(1)
            finally:
                self.executor.shutdown(wait=True)
                if self.certify_executor is not None:
                    if self.certifying is not None and not self.certifying[1].done():
                        cancel = getattr(self.manager, "cancel_certification", None)
                        if cancel is not None:
                            cancel()
                    self.certify_executor.shutdown(wait=True)
                    if self.certifying is not None and self.certifying[1].done():
                        command, future = self.certifying
                        try:
                            self._finish(command, *future.result())
                        except Exception as exc:
                            log.warning("shutdown %s", type(exc).__name__)
                            result = 1
                if self.pending is not None and result == 0:
                    command, future = self.pending
                    try:
                        code, output = future.result()
                        self._finish(command, code, output)
                    except Exception as exc:
                        log.warning("shutdown %s", type(exc).__name__)
                        result = 1
                try:
                    lock.execute(
                        text(
                            "SELECT pg_advisory_unlock(hashtext('aegisflow.system.ops'), hashtext(:install))"
                        ),
                        {"install": self.install_id},
                    )
                except Exception:
                    result = 1
        return result
