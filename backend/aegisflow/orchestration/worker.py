"""Bảo trì worker và hàng đợi stage."""

import argparse
import asyncio
import logging
import os
import shutil
import signal
import socket
import sys
import tempfile
from collections.abc import Callable
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep
from uuid import uuid4

import procrastinate
from sqlalchemy import Engine, func, select, text
from sqlalchemy.dialects.postgresql import insert

from aegisflow.api.blobs import BlobStore
from aegisflow.ask_manager.jobs import AskCycle
from aegisflow.bootstrap.worker import run_bootstrap
from aegisflow.context import agent_versions
from aegisflow.context.config import ConfigError, load_context_config
from aegisflow.db.engine import bound_locks, make_engine
from aegisflow.db.tables import runtime_probe, runtime_profile
from aegisflow.delivery.github_api import GitHubClient, GitHubFailed
from aegisflow.delivery.repositories import reconciliation_lookup, run_repository_operation
from aegisflow.delivery.transport import Transport
from aegisflow.diagrams.cycle import DiagramCycle
from aegisflow.effective_settings import effective as resolve_effective_settings
from aegisflow.effective_settings import mark_applied, run_revision
from aegisflow.execution import fake_repositories, outbox
from aegisflow.execution.adapter import StageAdapter
from aegisflow.execution.claude_build import CERTIFIED, builders, certified_binary
from aegisflow.execution.fake_adapter import FakeAdapter
from aegisflow.execution.routed_adapter import RoutedAdapter
from aegisflow.execution.system_stages import SystemStages
from aegisflow.library.serve import StageLibrary
from aegisflow.manager.cycle import CaseCycle
from aegisflow.ops import store as system_store
from aegisflow.orchestration import health
from aegisflow.orchestration.agent_runtime import AgentRuntime, prepare_registry
from aegisflow.orchestration.base_cycle import BaseCycle
from aegisflow.orchestration.base_refresh import refresh_one
from aegisflow.orchestration.close_cycle import CloseCycle
from aegisflow.orchestration.code_graph import discover
from aegisflow.orchestration.fairness import rebalance
from aegisflow.orchestration.graph_cycle import GraphCycle
from aegisflow.orchestration.merge_cycle import MergeCycle
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.orchestration.pull_watch import PullWatch
from aegisflow.orchestration.recovery import (
    reconcile_operations,
    recover,
    release_waiting,
    scan_expired,
    sweep_unknown,
)
from aegisflow.orchestration.registry import Registry, load_registry
from aegisflow.orchestration.relay import redeliver, relay
from aegisflow.orchestration.selector import settings_model_defaults
from aegisflow.runtime.account_cycle import AccountCycle, SigninCycle
from aegisflow.runtime.accounts import import_legacy
from aegisflow.runtime.cleanup import disk_low, sweep_runtime
from aegisflow.runtime.docker import Docker
from aegisflow.runtime.observe import retry_unknown
from aegisflow.runtime.observe import runtime_probe as observe_runtime
from aegisflow.runtime.probe import probe_binary
from aegisflow.runtime.worker_temp import temporary_root
from aegisflow.settings import Settings
from aegisflow.skills_import.cycle import SkillSearchCycle
from aegisflow.usage.policy import BudgetPolicy

_BUDGET = BudgetPolicy()
_SIDE_THREAD_STOP_TIMEOUT = 25.0

log = logging.getLogger(__name__)


@contextmanager
def system_claim_gate(engine: Engine, stopping: Callable[[], bool] = lambda: False):
    while not stopping():
        with engine.begin() as conn:
            acquired = conn.scalar(
                text("SELECT pg_try_advisory_xact_lock_shared(:key)"),
                {"key": system_store.WORKER_LOCK},
            )
            if acquired and not system_store.worker_waiting(conn):
                yield not stopping()
                return
        sleep(0.2)
    yield False


class RepositoryCycle:
    def __init__(
        self,
        engine: Engine,
        *,
        data_dir: Path,
        settings: Settings | None = None,
        clock: Callable[[], float] = monotonic,
        resolver=None,
        registry=None,
        policy=None,
    ) -> None:
        self.engine = engine
        self.registry = registry
        self.policy = policy
        self.resolver = resolver
        self.stop: Callable[[], bool] = lambda: False
        self.settings = settings or Settings(database_url="unused", data_dir=data_dir)
        self.data_dir = data_dir
        self.bootstrap_waiting: dict[str, datetime] = {}
        self.clock = clock
        self.last_reconcile = 0.0
        self.pull_watch = PullWatch(engine, data_dir=data_dir, clock=clock)
        self.merge_cycle = MergeCycle(
            engine,
            settings or Settings(database_url="unused", data_dir=data_dir),
            data_dir=data_dir,
            clock=clock,
        )
        self.close_cycle = CloseCycle(
            engine,
            settings or Settings(database_url="unused", data_dir=data_dir),
            data_dir=data_dir,
            clock=clock,
        )
        self.base_cycle = BaseCycle(
            engine,
            settings or Settings(database_url="unused", data_dir=data_dir),
            data_dir=data_dir,
            clock=clock,
        )
        self.base_cycle.resolver = resolver
        self.base_cycle.waiting = self.pull_watch.waiting
        self.merge_cycle.waiting = self.pull_watch.waiting
        self.close_cycle.waiting = self.merge_cycle.waiting

    def __call__(self) -> bool:
        with self.engine.begin() as conn:
            discovered = discover(conn)
        # Ở luồng này chứ không ở vòng bảo trì: GitHub treo không được chặn nhịp tim và thu hồi lượt.
        refreshed = discovered
        if self.settings.github == "real":
            try:
                refreshed = refresh_one(self.engine, data_dir=self.data_dir, stop=self.stop) or refreshed
            except Exception as error:
                log.warning("base_refresh %s", type(error).__name__)
        bootstrap_worked = False
        try:
            bootstrap_worked = run_bootstrap(
                self.engine,
                enabled=self.settings.bootstrap == "on",
                data_dir=self.data_dir,
                github_for=lambda token: GitHubClient(token),
                waiting=self.bootstrap_waiting,
            )
        except Exception:
            log.error("bootstrap_cycle_failed")
        merge_worked = False
        try:
            merge_worked = self.merge_cycle()
        except Exception:
            log.error("merge_cycle_failed")
        try:
            if self.close_cycle():
                return True
        except Exception as error:
            code = error.code if isinstance(error, GitHubFailed) else type(error).__name__
            log.warning("close_cycle %s", code)
        try:
            if self.base_cycle():
                return True
        except Exception:
            log.warning("base_cycle base_cycle_failed")
        if merge_worked:
            return True
        worked = run_repository_operation(
            self.engine,
            data_dir=self.data_dir,
            transport_for=lambda token: Transport(token),
            github_for=lambda token: GitHubClient(token),
            stop=self.stop,
        )
        now = self.clock()
        if not worked and now - self.last_reconcile >= 30:
            self.last_reconcile = now
            try:
                reconcile_operations(
                    self.engine,
                    lambda operation: reconciliation_lookup(
                        self.engine, data_dir=self.data_dir, operation=operation
                    ),
                    registry=self.registry,
                    policy=self.policy,
                    resolver=self.resolver,
                )
            except Exception as error:
                log.error("repository_reconcile %s", type(error).__name__)
        if not worked:
            try:
                worked = self.pull_watch()
            except Exception:
                log.error("pull_watch_failed")
        return worked or bootstrap_worked or refreshed


def _native_codex(settings: Settings) -> Settings:
    """`npm install -g` đặt `codex` là script node; hộp agent và phiên đăng nhập cần file thật."""
    from aegisflow.runtime.codex_driver import find_codex_binary

    if settings.codex_path is None:
        return settings
    try:
        return settings.model_copy(update={"codex_path": find_codex_binary(settings.codex_path)})
    except (OSError, ValueError):
        return settings


def _install_id(data_dir: Path) -> str:
    root = data_dir / "runtime"
    root.mkdir(parents=True, exist_ok=True)
    target = root / "install-id"
    if not target.exists():
        fd, name = tempfile.mkstemp(dir=root, prefix=".install-")
        try:
            with os.fdopen(fd, "w") as file:
                file.write(uuid4().hex)
            try:
                os.link(name, target)
            except FileExistsError:
                pass
        finally:
            os.unlink(name)
    return target.read_text().strip()


class WorkerService:
    def __init__(
        self,
        engine: Engine,
        store: BlobStore,
        adapter: StageAdapter,
        registry: Registry,
        policy: EnginePolicy,
        database_url: str,
        *,
        budget: BudgetPolicy = _BUDGET,
        claude_path: Path | None = None,
        codex_path: Path | None = None,
        docker: Docker | None = None,
        data_dir: Path | None = None,
        repositories: Callable[[], bool] | None = None,
        accounts_cycle: Callable[[], bool] | None = None,
        signin_cycle: Callable[[Callable[[], bool]], bool] | None = None,
        ask_cycle: AskCycle | None = None,
        manager_cycle: CaseCycle | None = None,
        settings: Settings | None = None,
        settings_revision: int | None = None,
        runtime: AgentRuntime | None = None,
    ) -> None:
        self.data_dir = data_dir
        self.docker = docker
        self.claude_path = claude_path
        self.codex_path = codex_path
        self._next_probe = 0.0
        self._next_runtime_retry = 0.0
        self._next_reconciliation_release = 0.0
        self._statistics_errors: set[str] = set()
        self._next_statistics = 0.0
        self._next_library = 0.0
        self._next_scan = 0.0
        self.engine = engine
        self.store = store
        self.adapter = adapter
        self.registry = registry
        self.policy = policy
        self.runtime = runtime or AgentRuntime(engine, adapter, registry, policy)
        self.budget = budget
        self.database_url = database_url
        self.worker_id = f"{socket.gethostname()}-{os.getpid()}-{uuid4().hex[:8]}"
        self._next_redelivery = 0.0
        self._running: set[str] = set()
        self._failed = False
        self.stopping = False
        self.force_stop = False
        self.repositories = repositories
        self.accounts_cycle = accounts_cycle
        self.signin_cycle = signin_cycle
        self.ask_cycle = ask_cycle
        self.manager_cycle = manager_cycle
        self.skill_search_cycle = SkillSearchCycle(engine, self.worker_id, store, docker=docker)
        self.settings = settings
        self.settings_revision = settings_revision
        self._draining = False
        self.graph_cycle = (
            GraphCycle(
                engine,
                data_dir,
                docker.install_id if docker else _install_id(data_dir),
                image=settings.graph_image if settings else None,
            )
            if data_dir
            else None
        )
        self.diagram_cycle = (
            DiagramCycle(
                engine,
                data_dir,
                docker.install_id if docker else _install_id(data_dir),
                image=settings.diagram_image if settings else None,
            )
            if data_dir and settings and settings.diagram_image
            else None
        )

    def _beat(self) -> None:
        with self.engine.begin() as conn:
            health.beat(conn, self.worker_id)

    def _repositories(self) -> int:
        if self.repositories is not None:
            return 0
        return outbox.drain(
            self.engine,
            fake_repositories.handlers(),
            give_up=fake_repositories.give_up_handlers(),
        )

    def _relay(self) -> int:
        if self.stopping or self._draining:
            return 0
        return relay(
            self.engine, self.registry, follow_base=self.policy.follow_base, resolver=self.runtime.registry
        )

    def _redeliver(self) -> int:
        if self.stopping or self._draining:
            return 0
        return redeliver(
            self.engine, self.registry, follow_base=self.policy.follow_base, resolver=self.runtime.registry
        )

    def _fairness(self) -> int:
        with self.engine.begin() as conn:
            return rebalance(conn)

    def _recover(self) -> int:
        with self.engine.connect() as conn:
            expired = scan_expired(conn, limit=None)
        # Lượt mất quyền còn nằm trong tiến trình này tự dừng trước; vòng sau mới thu hồi.
        mine = [item for item in expired if item.run_id not in self._running]
        started, count = monotonic(), 0
        for item in mine:
            if monotonic() - started > 20:
                break  # Docker chậm: trả lượt để worker còn kịp báo mình đang sống
            # Bản cấu hình hỏng không được giữ lại quyền ghi và ngân sách của lượt đã chết.
            prepared = prepare_registry(
                self.engine,
                item.project_id,
                item.request_id,
                self.registry,
                self.runtime.registry,
                fallback=True,
            )
            if prepared is None:
                continue
            pin, registry = prepared
            policy = self.policy if registry is self.registry else self.runtime.policy(pin)
            count += 1
            decision = recover(
                self.engine,
                item,
                observe_runtime(self.engine, self.docker, data_dir=self.data_dir, registry=registry),
                registry=registry,
                policy=policy,
                resolver=self.runtime.registry,
            )
            log.info("run_recovered %s %s", item.run_id, decision.action)
        return count

    def _sweep(self) -> None:
        sweep_unknown(self.engine, policy=self.policy)
        low = disk_low(self.store.root)
        with self.engine.begin() as conn:
            health.sweep_incidents(conn, policy=self.policy, budget=self.budget, disk_low=low)

    def _probe(self) -> None:
        for profile_id, path in (("claude-linux", self.claude_path), ("codex-linux", self.codex_path)):
            try:
                with self.engine.connect() as conn:
                    profile = (
                        conn.execute(select(runtime_profile).where(runtime_profile.c.id == profile_id))
                        .mappings()
                        .one_or_none()
                    )
                certified = profile and all(
                    profile[key] is not None for key in ("report", "report_digest", "certified_at")
                )
                expected = profile["binary_sha256"] if profile and certified else None
                values = probe_binary(
                    path, expected, cli="codex" if profile_id == "codex-linux" else "claude"
                )
                with self.engine.begin() as conn:
                    stmt = insert(runtime_probe).values(
                        profile_id=profile_id, checked_at=func.now(), **values
                    )
                    conn.execute(
                        stmt.on_conflict_do_update(
                            index_elements=[runtime_probe.c.profile_id],
                            set_={**values, "checked_at": func.now()},
                        )
                    )
            except Exception as error:
                log.warning("worker_probe %s %s", profile_id, type(error).__name__)

    def _library(self) -> None:
        from aegisflow.ask_manager.library_sources import agent_changes, decisions, documents, incidents, sync

        now = datetime.now(UTC)

        def again(result: tuple[int, int] | None) -> None:
            if result is None:  # worker khác đang giữ khóa, có thể đã treo: thử lại sớm
                self._next_library = monotonic() + 60

        def pages() -> None:
            drafts = documents(Path(__file__).resolve().parents[3])
            with self.engine.begin() as conn:
                bound_locks(conn)
                again(sync(conn, "document", drafts, now))

        def records(kind, source) -> None:
            with self.engine.begin() as conn:
                bound_locks(conn)
                again(sync(conn, kind, source(conn, now), now))

        # Nguồn nào lỗi thì chỉ nguồn đó giữ dữ liệu cũ; các nguồn khác vẫn cập nhật.
        for kind, run in (
            ("document", pages),
            ("incident", lambda: records("incident", incidents)),
            ("decision", lambda: records("decision", decisions)),
            ("agent_change", lambda: records("agent_change", agent_changes)),
        ):
            try:
                run()
            except Exception as error:
                self._failed = True
                log.error("maintenance library %s %s", kind, type(error).__name__)

    def _scan_library(self) -> None:
        from aegisflow.library import scan

        self._next_scan = monotonic() + 60
        version = self.policy.subject_version
        with self.engine.connect() as conn:
            library = scan.effective(conn, version)
        if library and scan.scan(
            self.engine, *library, data_dir=self.data_dir, installed_version=version, check_library=True
        ):
            self._next_scan = monotonic() + 5

    def tick(self) -> int:
        """Một lượt bảo trì. Phần này lỗi thì các phần sau vẫn chạy."""
        count = 0
        self._failed = False
        from aegisflow.ask_manager.schedule import run_due

        timezone = self.budget.timezone
        if self.settings is not None:
            from aegisflow.effective_settings import effective

            with self.engine.connect() as conn:
                timezone = effective(conn, self.settings).timezone
        parts = [
            ("beat", self._beat),
            ("repository", self._repositories),
            ("relay", self._relay),
            ("ask_schedule", lambda: run_due(self.engine, datetime.now(UTC), timezone)),
        ]
        if monotonic() >= self._next_reconciliation_release:
            self._next_reconciliation_release = monotonic() + 30
            parts.append(
                (
                    "release_waiting",
                    lambda: release_waiting(
                        self.engine,
                        registry=self.registry,
                        policy=self.policy,
                        resolver=self.runtime.registry,
                    ),
                )
            )
        if monotonic() >= self._next_redelivery:
            self._next_redelivery = monotonic() + 5
            parts.append(("redeliver", self._redeliver))
            if self.policy.select_accounts:
                from aegisflow.orchestration.quota_wait import wake_ready

                parts.append(
                    (
                        "quota_wake",
                        lambda: wake_ready(
                            self.engine,
                            self.registry,
                            self.policy,
                            resolver=self.runtime.registry,
                            policy_resolver=self.runtime.policy,
                        ),
                    )
                )
            parts.append(("recover", self._recover))
            parts.append(("sweep", self._sweep))
        if monotonic() >= self._next_statistics:
            self._next_statistics = monotonic() + 3600
            installed_version = self.policy.subject_version
            if installed_version is not None:
                from aegisflow.context.agent_statistics import refresh

                parts.append(("statistics", lambda: refresh(self.engine, installed_version)))
        if monotonic() >= self._next_library:
            self._next_library = monotonic() + 3600
            parts.append(("library", self._library))
            from aegisflow.ask_manager.history import prune

            parts.append(("prune", lambda: prune(self.engine, datetime.now(UTC))))
        if monotonic() >= self._next_scan:
            parts.append(("library_scan", self._scan_library))
        parts.append(("fairness", self._fairness))
        probe_due = monotonic() >= self._next_probe
        if probe_due:
            self._next_probe = monotonic() + 600
            parts.append(("probe", self._probe))
            parts.append(("beat", self._beat))
        if monotonic() >= self._next_runtime_retry:
            self._next_runtime_retry = monotonic() + 5
            parts.append(
                (
                    "retry_runtime",
                    lambda: retry_unknown(
                        self.engine,
                        self.docker,
                        data_dir=self.data_dir,
                        registry=self.registry,
                        policy=self.policy,
                        resolver=self.runtime.registry,
                    ),
                )
            )
            parts.append(("beat", self._beat))
        if probe_due:
            if self.data_dir is not None:
                root = self.data_dir
                parts.append(("cleanup_runtime", lambda: sweep_runtime(self.engine, self.docker, root)))
        for name, action in parts:
            try:
                result = action()
                if isinstance(result, int):
                    count += result
            except Exception as error:
                self._failed = True
                from aegisflow.context.agent_statistics import StatisticsVersionError

                if name == "statistics" and isinstance(error, StatisticsVersionError):
                    if error.version not in self._statistics_errors:
                        self._statistics_errors.add(error.version)
                        log.error("maintenance statistics %s %s", error.code, error.version[:10])
                else:
                    log.error("maintenance %s %s", name, type(error).__name__)
        return count

    def run(self, once: bool) -> None:
        maintenance_stop = Event()

        def terminate(signum: int, frame: object) -> None:
            self.stopping = True

        def maintenance() -> None:
            while not maintenance_stop.is_set():
                self.tick()
                maintenance_stop.wait(5 if self._failed else 0.5)

        async def work() -> None:
            app = procrastinate.App(
                connector=procrastinate.PsycopgConnector(
                    conninfo=self.database_url.replace("+psycopg", "", 1)
                )
            )

            @app.task(name="run_stage", queue="stages")
            def stage(project_id: str, run_id: str) -> None:
                self._running.add(run_id)
                try:
                    outcome = self.runtime.run(
                        self.engine,
                        self.store,
                        project_id,
                        run_id,
                        self.worker_id,
                        stop=lambda: self.force_stop,
                        budget=self.budget,
                        settings=self.settings,
                        claim_gate=lambda: system_claim_gate(
                            self.engine, lambda: self.stopping or self._draining or self.force_stop
                        ),
                        disk_low=disk_low(self.store.root),
                    )
                    log.info("stage_%s %s", outcome, run_id)
                finally:
                    self._running.discard(run_id)

            imported = False
            settings_checked_at = monotonic()
            while not self.stopping:
                try:
                    if not imported:
                        if self.settings is not None:
                            with self.engine.begin() as conn:
                                import_legacy(conn, self.settings)
                        imported = True
                    async with app.open_async():
                        while not self.stopping:
                            count = self.tick() if once else 0
                            task = asyncio.create_task(
                                app.run_worker_async(
                                    queues=["stages"],
                                    concurrency=3,
                                    wait=not once,
                                    install_signal_handlers=False,
                                    delete_jobs="successful",
                                    fetch_job_polling_interval=1.0,
                                    shutdown_graceful_timeout=25,
                                )
                            )
                            while not task.done() and not self.stopping:
                                await asyncio.wait({task}, timeout=0.2)
                                if (
                                    not once
                                    and self.settings_revision is not None
                                    and monotonic() - settings_checked_at >= 5
                                ):
                                    settings_checked_at = monotonic()
                                    with self.engine.connect() as conn:
                                        self._draining = run_revision(conn) != self.settings_revision
                                # Chờ stage đang chạy xong mới dừng: các vòng khác (hỏi Manager, repo,
                                # đăng nhập) vẫn làm việc, và SIGTERM vẫn đi đường dừng bình thường.
                                if self._draining and not self._running:
                                    self.stopping = True
                            if self.stopping and not task.done():
                                task.cancel()

                                async def force() -> None:
                                    await asyncio.sleep(20)
                                    self.force_stop = True

                                timer = asyncio.create_task(force())
                                try:
                                    await task
                                except asyncio.CancelledError:
                                    pass
                                finally:
                                    timer.cancel()
                                return
                            await task
                            if once:
                                with self.engine.connect() as conn:
                                    due = conn.scalar(
                                        text(f"SELECT EXISTS (SELECT 1 FROM procrastinate_jobs WHERE {_DUE})")
                                    )
                                if not count and not due:
                                    return
                except Exception as error:
                    log.error("worker_error %s", type(error).__name__)
                    if once:
                        raise
                    deadline = monotonic() + 5
                    while not self.stopping and monotonic() < deadline:
                        await asyncio.sleep(0.2)

        signal.signal(signal.SIGTERM, terminate)
        signal.signal(signal.SIGINT, terminate)
        repository_stop = Event()
        if isinstance(self.repositories, RepositoryCycle):
            self.repositories.stop = lambda: repository_stop.is_set() or self.stopping
        if once and self.repositories is not None:
            while not self.stopping and self.repositories():
                pass
        if once and self.accounts_cycle is not None:
            for _ in range(100):
                if not self.accounts_cycle():
                    break
        thread = None if once else Thread(target=maintenance, daemon=True)
        repository_thread = None
        if isinstance(self.accounts_cycle, AccountCycle):
            self.accounts_cycle.stop = repository_stop

        def repositories() -> None:
            while not repository_stop.is_set():
                try:
                    if self.repositories is not None and not self.repositories():
                        repository_stop.wait(1)
                except Exception as error:
                    log.error("repository %s", type(error).__name__)
                    repository_stop.wait(5)

        def accounts_loop() -> None:
            while not repository_stop.is_set():
                try:
                    if self.accounts_cycle is not None and not self.accounts_cycle():
                        repository_stop.wait(1)
                except Exception as error:
                    log.error("account_cycle %s", type(error).__name__)
                    repository_stop.wait(5)

        def signin_loop() -> None:
            while not repository_stop.is_set():
                try:
                    if self.signin_cycle is not None and not self.signin_cycle(
                        lambda: repository_stop.is_set() or self.stopping
                    ):
                        repository_stop.wait(1)
                except Exception as error:
                    log.error("signin_cycle %s", type(error).__name__)
                    repository_stop.wait(5)

        def ask_loop() -> None:
            while not repository_stop.is_set() and not self.stopping:
                try:
                    if self.ask_cycle is not None:
                        self.ask_cycle.run(lambda: repository_stop.is_set() or self.stopping)
                except Exception as error:
                    log.error("ask_cycle %s", type(error).__name__)
                    repository_stop.wait(1)

        def manager_loop() -> None:
            while not repository_stop.is_set() and not self.stopping:
                try:
                    if self.manager_cycle is not None and not self.manager_cycle.run(
                        lambda: repository_stop.is_set() or self.stopping
                    ):
                        repository_stop.wait(1)
                except Exception:
                    log.error("manager_cycle failed")
                    repository_stop.wait(1)

        def skill_search_loop() -> None:
            while not repository_stop.is_set() and not self.stopping:
                try:
                    if not self.skill_search_cycle.run(lambda: repository_stop.is_set() or self.stopping):
                        repository_stop.wait(1)
                except Exception:
                    log.error("skill_search_cycle failed")
                    repository_stop.wait(1)

        def diagram_loop() -> None:
            while not repository_stop.is_set() and not self.stopping:
                try:
                    if self.diagram_cycle is not None and not self.diagram_cycle.run(
                        lambda: repository_stop.is_set() or self.stopping
                    ):
                        repository_stop.wait(2)
                except Exception:
                    log.error("diagram_cycle failed")
                    repository_stop.wait(5)

        diagram_thread = Thread(target=diagram_loop, daemon=True) if not once and self.diagram_cycle else None

        def graph_loop() -> None:
            cleanup_at = 0.0
            while not repository_stop.is_set() and not self.stopping:
                try:
                    if self.data_dir is not None and monotonic() >= cleanup_at:
                        from aegisflow.admin.graph_retention import collect_graphs

                        collect_graphs(self.engine, self.data_dir, archived_only=True)
                        cleanup_at = monotonic() + 30
                    if self.graph_cycle is not None and not self.graph_cycle.run(
                        lambda: repository_stop.is_set() or self.stopping
                    ):
                        repository_stop.wait(1)
                except Exception:
                    log.error("graph_cycle failed")
                    repository_stop.wait(5)

        graph_thread = Thread(target=graph_loop, daemon=True) if not once and self.graph_cycle else None
        skill_search_thread = Thread(target=skill_search_loop, daemon=True) if not once else None
        manager_thread = Thread(target=manager_loop, daemon=True) if not once and self.manager_cycle else None
        ask_thread = Thread(target=ask_loop, daemon=True) if not once and self.ask_cycle else None
        signin_thread = Thread(target=signin_loop, daemon=True) if not once and self.signin_cycle else None
        account_thread = (
            Thread(target=accounts_loop, daemon=True) if not once and self.accounts_cycle else None
        )
        if not once and self.repositories is not None:
            repository_thread = Thread(target=repositories, daemon=True)
        try:
            if diagram_thread is not None:
                diagram_thread.start()
            if graph_thread is not None:
                graph_thread.start()
            if skill_search_thread is not None:
                skill_search_thread.start()
            if manager_thread is not None:
                manager_thread.start()
            if ask_thread is not None:
                ask_thread.start()
            if signin_thread is not None:
                signin_thread.start()
            if account_thread is not None:
                account_thread.start()
            if thread is not None:
                thread.start()
            if repository_thread is not None:
                repository_thread.start()
            asyncio.run(work())
        finally:
            maintenance_stop.set()
            repository_stop.set()
            if thread is not None:
                thread.join()
            deadline = monotonic() + _SIDE_THREAD_STOP_TIMEOUT
            if repository_thread is not None:
                repository_thread.join(timeout=max(0, deadline - monotonic()))
            if account_thread is not None:
                account_thread.join(timeout=max(0, deadline - monotonic()))
            if signin_thread is not None:
                signin_thread.join(timeout=max(0, deadline - monotonic()))
            if diagram_thread is not None:
                diagram_thread.join(timeout=max(0, deadline - monotonic()))
            if graph_thread is not None:
                graph_thread.join(timeout=max(0, deadline - monotonic()))
            if skill_search_thread is not None:
                skill_search_thread.join(timeout=min(3, max(0, deadline - monotonic())))
            if manager_thread is not None:
                manager_thread.join(timeout=min(3, max(0, deadline - monotonic())))
            if ask_thread is not None:
                # Đã dừng thì câu trả lời về muộn cũng bị bỏ; lượt gọi treo được worker sau đối soát.
                ask_thread.join(timeout=min(3, max(0, deadline - monotonic())))
            try:
                with self.engine.begin() as conn:
                    health.stop(conn, self.worker_id)
            except Exception as error:
                log.error("worker_stop %s", type(error).__name__)
            self.engine.dispose()


_DUE = """queue_name = 'stages' AND status = 'todo'
    AND (scheduled_at IS NULL OR scheduled_at <= clock_timestamp())"""


def run_until_idle(
    engine: Engine,
    store: BlobStore,
    adapter: StageAdapter,
    registry: Registry,
    policy: EnginePolicy,
    *,
    limit: int = 200,
    budget: BudgetPolicy = _BUDGET,
    runtime: AgentRuntime | None = None,
) -> int:
    runtime = runtime or AgentRuntime(engine, adapter, registry, policy)
    count = 0
    processed = 0
    worker_id = f"inline-{uuid4().hex}"
    while processed < limit:
        if policy.follow_base:
            refresh_one(engine, data_dir=store.root)
        changes = relay(
            engine, registry, follow_base=policy.follow_base, resolver=runtime.registry
        ) + redeliver(engine, registry, follow_base=policy.follow_base, resolver=runtime.registry)
        with engine.begin() as conn:
            row = conn.execute(
                text(f"""DELETE FROM procrastinate_jobs WHERE id = (
                SELECT id FROM procrastinate_jobs WHERE {_DUE}
                ORDER BY priority DESC, id FOR UPDATE SKIP LOCKED LIMIT 1
            ) RETURNING args""")
            ).first()
        if row is None:
            if not changes:
                break
            continue
        outcome = runtime.run(
            engine,
            store,
            row.args["project_id"],
            row.args["run_id"],
            worker_id,
            budget=budget,
            disk_low=disk_low(store.root),
        )
        processed += 1
        count += outcome in ("accepted", "failed", "stopped", "rejected")
    return count


def main() -> int:
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--once", action="store_true")
    group.add_argument("--loop", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)
    for handler in logging.getLogger().handlers:
        handler.addFilter(lambda record: record.name == __name__ or record.name.startswith("aegisflow."))
    stack = ExitStack()
    try:
        settings = _native_codex(Settings.from_env(os.environ))
        if settings.claude_account or settings.codex_account:
            log.info("legacy account environment variables ignored")
        root = Path(__file__).resolve().parents[3]
        registry = load_registry(root)
        engine = make_engine(settings.database_url)
        with engine.begin() as conn:
            while True:
                before = run_revision(conn)
                resolved = _native_codex(resolve_effective_settings(conn, settings))
                settings_revision = run_revision(conn)
                if before == settings_revision:
                    settings = resolved
                    break
            mark_applied(conn, "worker", settings_revision)
        docker = Docker(_install_id(settings.data_dir)) if shutil.which("docker") else None
        stack.enter_context(temporary_root(settings.data_dir, docker))
        fake = FakeAdapter(registry)
        adapter: StageAdapter = fake
        available_builders = {}
        try:
            config = load_context_config(root, registry, settings.parsed_skill_roots())
        except (ConfigError, OSError):
            if settings.execution == "claude":
                raise
            config = None  # Bản mô phỏng không cần prompt.
        bundle = agent_versions.installed_bundle(root, settings) if config else None
        if bundle is not None:
            with engine.begin() as conn:
                agent_versions.save(conn, bundle, "installed", bundle.version)
        installed_library = None
        if bundle is not None and getattr(bundle, "library_policy", None) is not None:
            loaded = agent_versions.materialize(bundle)
            assert loaded.library is not None and loaded.library_policy is not None
            installed_library = StageLibrary(loaded.library, loaded.library_policy)
        if settings.execution == "claude":
            assert config is not None
            available_builders = builders(engine, settings, docker)
            adapter = RoutedAdapter(
                engine,
                settings,
                registry,
                config,
                skill_roots=settings.parsed_skill_roots(),
                store=BlobStore(settings.data_dir),
                fake=fake,
                build=available_builders["claude"],
                builds=available_builders,
                certified=CERTIFIED,
                library=installed_library,
                system_stages=SystemStages(
                    engine,
                    BlobStore(settings.data_dir),
                    settings,
                    root=root,
                    docker=docker,
                    registry=registry,
                    context_config=config,
                    library=installed_library,
                ),
            )
        policy = EnginePolicy(
            select_accounts=settings.execution == "claude",
            model_defaults=settings_model_defaults(settings) if settings.execution == "claude" else (),
            follow_base=settings.github == "real",
            subject_version=bundle.version if bundle else None,
        )
        store = BlobStore(settings.data_dir)

        def factory(loaded):
            library = (
                StageLibrary(loaded.library, loaded.library_policy)
                if loaded.library is not None and loaded.library_policy is not None
                else None
            )
            version_settings = settings.model_copy(
                update={
                    "knowledge": loaded.knowledge,
                    **{f"{model.cli}_model_{model.tier}": model.model for model in loaded.model_defaults},
                }
            )
            version_fake = FakeAdapter(loaded.registry)
            if settings.execution != "claude":
                return version_fake
            return RoutedAdapter(
                engine,
                version_settings,
                loaded.registry,
                loaded.config,
                skill_roots=loaded.skill_roots,
                store=store,
                fake=version_fake,
                build=available_builders["claude"],
                builds=available_builders,
                certified=CERTIFIED,
                library=library,
                system_stages=SystemStages(
                    engine,
                    store,
                    version_settings,
                    root=loaded.root,
                    docker=docker,
                    registry=loaded.registry,
                    context_config=loaded.config,
                    skill_roots=loaded.skill_roots,
                    product_root=root,
                    library=library,
                ),
            )

        runtime = AgentRuntime(engine, adapter, registry, policy, factory=factory)
        service = WorkerService(
            engine,
            BlobStore(settings.data_dir),
            adapter,
            registry,
            policy,
            settings.database_url,
            runtime=runtime,
            budget=settings.budget_policy(),
            claude_path=settings.claude_path,
            codex_path=settings.codex_path,
            docker=docker,
            data_dir=settings.data_dir,
            accounts_cycle=AccountCycle(
                engine,
                settings.data_dir,
                docker=docker,
                model_defaults=settings_model_defaults(settings),
                github_mode=settings.github,
                binaries={
                    cli: certified_binary(engine, path, f"{cli}-linux", cli)
                    for cli, path in (("claude", settings.claude_path), ("codex", settings.codex_path))
                    if path is not None
                },
            ),
            signin_cycle=SigninCycle(engine, settings.data_dir, settings.claude_path, settings.codex_path),
            settings=settings,
            settings_revision=settings_revision,
            repositories=RepositoryCycle(
                engine,
                data_dir=settings.data_dir,
                settings=settings,
                resolver=runtime.registry,
                registry=registry,
                policy=policy,
            )
            if settings.github == "real"
            else None,
        )
        from aegisflow.ask_manager.service import answer_call, ask_cycle
        from aegisflow.orchestration.selector import model_defaults

        service.ask_cycle = ask_cycle(engine, settings, registry, config, bundle, root, service.worker_id)
        service.manager_cycle = CaseCycle(
            engine,
            service.worker_id,
            registry,
            store,
            budget=settings.budget_policy(),
            defaults=model_defaults(policy),
            call=answer_call(engine, settings),
            code_map_install=docker.install_id if docker else None,
        )
        service.skill_search_cycle = SkillSearchCycle(
            engine,
            service.worker_id,
            store,
            registry=registry,
            config=config,
            call=answer_call(engine, settings),
            defaults=model_defaults(policy),
            budget=settings.budget_policy(),
            bundle=bundle,
            docker=docker,
        )
        service.run(args.once)
    except Exception as error:
        log.error("worker_exit %s", type(error).__name__)
        return 1
    finally:
        stack.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
