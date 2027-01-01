"""Điều phối một lượt Claude và thu hồi tài nguyên của lượt đó."""

import hashlib
import logging
import os
import stat
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep
from typing import Literal, cast

from sqlalchemy import func, select
from sqlalchemy.engine import Engine

from aegisflow.api.blobs import BlobStore
from aegisflow.context.projection import mask_secrets, store_masked
from aegisflow.contracts.artifacts import ArtifactError
from aegisflow.contracts.entities import ErrorKind
from aegisflow.contracts.execution import ToolReceipt
from aegisflow.db.tables import runtime_account
from aegisflow.execution.adapter import LastError, StageInput, StageResult
from aegisflow.orchestration.selector import open_account_attempts
from aegisflow.runtime.activity import ActivityLog
from aegisflow.runtime.binding import BoundCommand
from aegisflow.runtime.broker import Broker, BrokerScope
from aegisflow.runtime.capacity import DiskGuard, acquire_slot
from aegisflow.runtime.conformance import certified_code_map
from aegisflow.runtime.controller import CliSession, TestEndpoint, run_cli
from aegisflow.runtime.docker import Docker, DockerError
from aegisflow.runtime.driver import CliDriver
from aegisflow.runtime.gates import account_lock, close_attempt, may_spawn, open_attempt, record_container
from aegisflow.runtime.login import LoginRejected, borrow_login, codex_login_path, read_login, run_alive
from aegisflow.runtime.network import Allow, NetworkPool, RequestNetwork
from aegisflow.runtime.output import ToolOutput
from aegisflow.runtime.process import terminate
from aegisflow.runtime.profiles import BinaryIdentity
from aegisflow.runtime.run_usage import read_run_usage, usage_records
from aegisflow.runtime.sandbox import Grant, Limits, Snapshot, build_spec, ensure_image
from aegisflow.runtime.spool import SpoolConflict, SpoolCorrupt, SpoolHeader, SpoolWriter, replay
from aegisflow.runtime.submit import OutputBox
from aegisflow.runtime.tree import TreeRejected
from aegisflow.settings import Settings

log = logging.getLogger("aegisflow.runtime")


def credential_for(
    account: Path, cli: str, kind: str | None = None, *, verify: bool = False
) -> Literal["api_key", "chatgpt", "claude_login"]:
    if kind == "claude_login":
        from aegisflow.runtime.login import claude_login_present

        if (
            cli != "claude"
            or not claude_login_present(account / "login")
            or any(os.path.lexists(account / name) for name in ("token", "auth.json"))
        ):
            raise LoginRejected("login_invalid")
        return "claude_login"
    if cli != "codex" and os.path.lexists(account / "login"):
        raise LoginRejected("login_invalid")
    login = codex_login_path(account).exists()
    token = (account / "token").exists()
    if login == token or (login and cli != "codex"):
        raise LoginRejected("login_invalid")
    if cli == "claude" and kind is None:
        raise LoginRejected("login_invalid")
    inferred = "chatgpt" if login else "api_key"
    if kind is not None:
        if kind not in ({"api_key"} if cli == "claude" else {"chatgpt", "api_key"}):
            raise LoginRejected("login_invalid")
        if (kind == "chatgpt") != login:
            raise LoginRejected("login_invalid")
        inferred = kind
    if login:
        read_login(codex_login_path(account))
    elif verify:
        try:
            fd = os.open(account / "token", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as file:
                info = os.fstat(file.fileno())
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_mode & 0o7777 != 0o600
                    or info.st_uid != os.getuid()
                    or not 0 < info.st_size <= 8192
                ):
                    raise LoginRejected("login_invalid")
                raw = file.read(8193)
            if not raw or len(raw) > 8192 or any(not 33 <= c <= 126 for c in raw):
                raise LoginRejected("login_invalid")
        except OSError:
            raise LoginRejected("login_invalid") from None
    return cast(Literal["api_key", "chatgpt", "claude_login"], inferred)


class CliAdapter:
    def __init__(
        self,
        *,
        driver: CliDriver,
        engine: Engine,
        docker: Docker,
        settings: Settings,
        profile_id: str,
        account_id: str,
        binary: Callable[[], BinaryIdentity],
        prompt: Callable[[StageInput], str],
        workspace: Callable[[StageInput, Grant], Snapshot],
        collect: Callable[[StageInput, Snapshot, Path, OutputBox | None], None],
        model: str,
        commands: Mapping[str, BoundCommand] | None,
        rebind: Callable[[str], BoundCommand],
        allow_write: bool,
        test_endpoint: TestEndpoint | None = None,
        network: Callable[[str], AbstractContextManager] | None = None,
        skills: Callable[[StageInput, Grant], Snapshot | None] | None = None,
        outputs: Callable[[StageInput], OutputBox] | None = None,
        on_outputs: Callable[[StageInput, tuple[tuple[str, int], ...]], None] | None = None,
        unfinished: Callable[[StageInput, Snapshot, ErrorKind], bytes | None] | None = None,
        code_map: Callable | None = None,
    ):
        self.driver = driver
        self.engine, self.docker, self.settings = engine, docker, settings
        self.profile_id, self.account_id = profile_id, account_id
        self.binary, self.prompt, self.workspace, self.collect = binary, prompt, workspace, collect
        self.model, self.test_endpoint, self.network = model, test_endpoint, network
        self.commands, self.rebind, self.allow_write = commands, rebind, allow_write
        self.skills = skills
        self.outputs = outputs
        self.on_outputs = on_outputs
        self.unfinished = unfinished
        self.code_map = code_map

    @contextmanager
    def _network(
        self, request_id: str, credential: Literal["api_key", "chatgpt", "claude_login"]
    ) -> Iterator[RequestNetwork]:
        network = RequestNetwork(
            self.docker,
            request_id,
            tuple(Allow(host=host, port=443) for host in self.driver.hosts(credential))
            if credential != "api_key"
            else (),
            pool=NetworkPool(),
        )
        try:
            yield network if credential == "api_key" else network.start()
        finally:
            network.close()

    def run(self, stage_input: StageInput, output_dir: Path, stop: Callable[[], bool]) -> StageResult:
        route = stage_input.route
        account_id = route.account_id if route else self.account_id
        account = self.settings.data_dir / "runtime/accounts" / account_id
        if route is None:
            try:
                kind = None
                if self.driver.cli == "claude":
                    with self.engine.connect() as conn:
                        account_row = (
                            conn.execute(
                                select(runtime_account.c.kind).where(runtime_account.c.id == account_id)
                            )
                            .mappings()
                            .one_or_none()
                        )
                    kind = account_row["kind"] if account_row else None
                credential_for(account, self.driver.cli, kind)
            except LoginRejected:
                return StageResult(error_kind=ErrorKind.AUTH, model_called=False)
        identity = self.binary()
        short = hashlib.sha256(stage_input.attempt_id.encode()).hexdigest()[:16]
        run_dir = self.settings.data_dir.resolve() / "runtime" / short
        map_certified = False

        def inspect_map_certificate(profile) -> None:
            nonlocal map_certified
            if self.code_map is None or not certified_code_map(
                profile["report"], profile["report_digest"], self.profile_id
            ):
                return
            certified = profile["report"]["profile"]
            map_certified = (
                certified.get("binary_sha256") == identity.sha256
                and certified.get("version") == identity.version
                and certified.get("cli") == self.driver.cli
            )

        with self.engine.begin() as conn:
            deadline = monotonic() + (5 if route is not None else 0)
            acquired = account_lock(conn, account_id)
            while not acquired and monotonic() < deadline and not stop():
                sleep(min(0.05, max(0, deadline - monotonic())))
                acquired = account_lock(conn, account_id)
            reason = None if acquired else "account_busy"
            if reason is None:
                reason = may_spawn(
                    conn,
                    self.settings,
                    self.profile_id,
                    account_id,
                    identity,
                    pinned=route is not None,
                    profile_observer=inspect_map_certificate if self.code_map is not None else None,
                )
            row = (
                conn.execute(
                    select(runtime_account).where(runtime_account.c.id == account_id).with_for_update()
                )
                .mappings()
                .one_or_none()
            )
            epoch = row["epoch"] if row is not None else None
            if reason is None and row is not None:
                attempts = open_account_attempts().subquery()
                running = (
                    conn.scalar(
                        select(func.count())
                        .select_from(attempts)
                        .where(
                            attempts.c.account_id == account_id,
                            (attempts.c.attempt_id != stage_input.attempt_id)
                            | (attempts.c.project_id != stage_input.project_id),
                        )
                    )
                    or 0
                )
                limit = 1 if row["quota_exhausted_at"] else row["max_parallel"]
                if running >= limit:
                    reason = "account_busy"
            if reason is None and route and epoch != route.account_epoch:
                reason = "account_epoch_changed"
            if reason is not None:
                log.warning("spawn_refused %s", reason)
                retry = (route is not None and reason in ("account_busy", "account_epoch_changed")) or (
                    route is None
                    and reason == "account_busy"
                    and (
                        codex_login_path(account).exists()
                        or (row is not None and row["kind"] == "claude_login")
                    )
                )
                return StageResult(
                    error_kind=ErrorKind.CRASH if retry else ErrorKind.AUTH, model_called=False
                )
            if row is None:
                return StageResult(error_kind=ErrorKind.AUTH, model_called=False)
            try:
                credential = credential_for(account, self.driver.cli, row["kind"], verify=route is not None)
            except LoginRejected:
                return StageResult(error_kind=ErrorKind.AUTH, model_called=False)
            assert epoch is not None
            open_attempt(
                conn,
                stage_input.project_id,
                stage_input.attempt_id,
                self.profile_id,
                account_id,
                epoch,
                short,
                route=route,
            )

        stopped, finished = Event(), Event()

        def poll() -> None:
            while not finished.wait(0.2):
                if stop():
                    stopped.set()
                    return

        if stop():
            stopped.set()
        thread = Thread(target=poll, daemon=True)
        thread.start()
        snapshot = skill_snapshot = slot = sandbox = guard = broker = network_context = None
        stored_outputs: list[tuple[str, int]] = []
        blob_store = BlobStore(self.settings.data_dir)

        def store_output(content: bytes) -> str:
            digest = blob_store.write(content)
            stored_outputs.append((digest, len(content)))
            return digest

        outcome = None
        box = None
        extinction = "unknown"
        created = False
        resources_started = False
        loan_context = loan = None
        loan_entered = False
        login_error = None
        tree_error: TreeRejected | None = None
        try:
            if credential in ("chatgpt", "claude_login"):

                def alive(run_id: str) -> bool:
                    return run_alive(self.engine, self.docker, run_id)

                loan_context = borrow_login(
                    self.settings.data_dir,
                    account_id,
                    short,
                    stop=stopped.is_set,
                    wait_s=3600,
                    alive=alive,
                    kind=credential,
                )
                loan = loan_context.__enter__()
                loan_entered = True
            resources_started = True
            grant = Grant(
                install_id=self.docker.install_id,
                attempt_id=stage_input.attempt_id,
                request_id=stage_input.request_id,
                generation=stage_input.generation,
                policy_epoch=epoch,
                writable=self.allow_write,
            )
            snapshot = self.workspace(stage_input, grant)
            skill_snapshot = self.skills(stage_input, grant) if self.skills else None
            run_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            (run_dir / "run").mkdir(mode=0o700, exist_ok=True)
            (run_dir / "state").mkdir(mode=0o700, exist_ok=True)
            slot = acquire_slot(
                self.docker,
                run_dir.parent / "slots.lock",
                attempt_id=stage_input.attempt_id,
                wait_s=0.2,
                stop=stopped,
            )
            limits = Limits()
            spec = build_spec(grant, snapshot, limits, image=ensure_image(self.docker), skills=skill_snapshot)
            sandbox = slot.start(spec)
            guard = DiskGuard(
                self.docker,
                sandbox,
                tuple(
                    v
                    for v in (
                        snapshot.volume,
                        skill_snapshot.volume if skill_snapshot else None,
                        sandbox.scratch,
                    )
                    if v
                ),
                limits.disk_bytes,
            )
            guard.start()
            network_context = (
                self.network(stage_input.request_id)
                if self.network
                else self._network(stage_input.request_id, credential)
            )
            net = network_context.__enter__()
            spool = SpoolWriter(
                run_dir / "state/tools.spool",
                SpoolHeader(stage_input.attempt_id, stage_input.generation, epoch, short),
                max_bytes=16 * 1024 * 1024,
            )

            def epoch_now() -> int:
                with self.engine.connect() as conn:
                    value = conn.scalar(
                        select(runtime_account.c.epoch).where(runtime_account.c.id == account_id)
                    )
                return value if value is not None else -1

            def on_receipt(receipt: ToolReceipt, raw: bytes | None) -> None:
                spool.append("receipt", receipt.model_dump_json().encode())

            session_socket = str(run_dir / "run/broker.sock")
            if len(os.fsencode(session_socket)) > 100:  # giới hạn của Unix socket
                session_socket = os.path.relpath(session_socket)
            box = self.outputs(stage_input) if self.outputs else None

            def ask_map(kind: str, name: str) -> ToolOutput:
                assert self.code_map is not None
                return self.code_map(
                    kind, name, lambda: stopped.is_set() or broker is None or not broker._valid()
                )

            broker = Broker(
                sandbox,
                socket_path=session_socket,
                scope=BrokerScope(stage_input.attempt_id, stage_input.generation, epoch),
                allow_write=self.allow_write,
                commands=self.commands,
                rebind=self.rebind,
                epoch_now=epoch_now,
                on_receipt=on_receipt,
                outputs=box,
                store_raw=store_masked(store_output),
                on_activity=ActivityLog(self.engine, stage_input.project_id, stage_input.attempt_id),
                code_map=ask_map if self.code_map is not None and map_certified else None,
                code_map_stop=stopped.is_set,
            )
            session = CliSession(
                cli=self.driver.cli,
                attempt_id=stage_input.attempt_id,
                request_id=stage_input.request_id,
                generation=stage_input.generation,
                policy_epoch=epoch,
                binary=identity,
                tools=broker.offered_tools,
                prompt=self.prompt(stage_input),
                model=route.model if route else self.model,
                effort=route.effort if route else None,
                provider_origin=row["custom_origin"],
                api_path=row["api_path"] or "/v1",
                auth_style="x-api-key" if row["auth_style"] == "x_api_key" else row["auth_style"],
                proxy_url=net.proxy_url or "http://127.0.0.1:9",
                network=net.internal,
                credential=credential,
                token_path=account / "token" if credential not in ("chatgpt", "claude_login") else None,
                data_dir=self.settings.data_dir,
                timeout_s=3600,
            )

            def started(identifier: str, _: str) -> None:
                # Ghi trước khi container chạy, lúc đó Docker chưa có thời điểm bắt đầu.
                with self.engine.begin() as conn:
                    record_container(
                        conn,
                        stage_input.project_id,
                        stage_input.attempt_id,
                        identifier,
                        datetime.now(UTC),
                    )

            created = True  # từ đây model có thể đã được gọi, kể cả khi run_cli lỗi
            outcome = run_cli(
                self.docker,
                session,
                broker,
                stop=stopped,
                on_started=started,
                loan=loan,
                test_endpoint=self.test_endpoint,
            )
            extinction = outcome.extinction
        except TreeRejected as error:
            tree_error = error
        except LoginRejected as error:
            login_error = error.code
        except Exception as error:
            log.warning(
                "adapter_failed %s %s",
                type(error).__name__,
                error.code if isinstance(error, DockerError) else "unknown",
            )
        finally:
            finished.set()
            thread.join()

            def cleanup(operation: Callable[[], object]) -> None:
                try:
                    operation()
                except Exception as error:
                    log.warning(
                        "cleanup_failed %s %s",
                        type(error).__name__,
                        error.code if isinstance(error, DockerError) else "unknown",
                    )

            if outcome is None and resources_started:

                def end() -> None:
                    nonlocal extinction
                    extinction = terminate(self.docker, stage_input.attempt_id, 20).extinction

                cleanup(end)
            elif outcome is None:
                extinction = "confirmed"
            if broker is not None:
                cleanup(broker.stop)
            if box is not None:
                cleanup(box.close)
            if guard is not None:
                cleanup(guard.stop)
                cleanup(lambda: guard.join(35))
            if sandbox is not None:
                cleanup(sandbox.close)
            if slot is not None:
                cleanup(slot.release)
            if network_context is not None:
                cleanup(lambda: network_context.__exit__(None, None, None))
            cleanup(lambda: self._close(stage_input, extinction, outcome.exit_code if outcome else None))
            if loan_entered and loan_context is not None:
                cleanup(lambda: loan_context.__exit__(None, None, None))
            callback = self.on_outputs
            if broker is not None and callback is not None:
                cleanup(lambda: callback(stage_input, tuple(stored_outputs)))
        refusal = None
        error_kind: ErrorKind | None = ErrorKind.CRASH
        if login_error in ("login_invalid", "login_mismatch"):
            error_kind = ErrorKind.AUTH
        if outcome is not None:
            if outcome.reason == "timeout":
                error_kind = ErrorKind.TIMEOUT
            elif outcome.reason == "exited" and outcome.exit_code == 0 and extinction == "confirmed":
                error_kind = None
            elif outcome.reason == "exited":
                try:
                    stdout = b"".join(
                        f.payload for f in replay(outcome.spool_path, 0).frames if f.kind == "stdout"
                    )
                    refusal = self.driver.refusal(stdout)
                    # Task 5a thay ánh xạ tạm này bằng chính sách riêng.
                    error_kind = (
                        {
                            "quota": ErrorKind.QUOTA,
                            "rate_limit": ErrorKind.QUOTA,
                            "auth": ErrorKind.AUTH,
                            "model": ErrorKind.CRASH,
                            "unknown": ErrorKind.CRASH,
                        }[refusal.kind]
                        if refusal
                        else ErrorKind.CRASH
                    )
                except (OSError, SpoolCorrupt, SpoolConflict):
                    error_kind = ErrorKind.CRASH
        # Chưa tới run_cli thì chắc chắn chưa có lượt gọi model nào.
        usage = (
            read_run_usage(
                run_dir, adapter_version=self.driver.adapter_version(identity.version), driver=self.driver
            )
            if created
            else None
        )
        unfinished, cause = None, None
        if tree_error is not None:
            error_kind = ErrorKind.SANDBOX_VIOLATION
            cause = LastError(
                code="tree_" + tree_error.code,
                items=(mask_secrets(tree_error.path.encode("utf-8", "replace")).decode()[:200],)
                if tree_error.path is not None
                else (),
            )
        try:
            if error_kind is None and snapshot is not None:
                if box is not None and (missing := box.missing()):
                    error_kind = ErrorKind.ARTIFACT_INVALID
                    cause = LastError(code="output_missing", items=missing[:20])
                else:
                    self.collect(stage_input, snapshot, output_dir, box)
        except TreeRejected as error:
            error_kind = ErrorKind.SANDBOX_VIOLATION
            cause = LastError(
                code="tree_" + error.code,
                items=(mask_secrets(error.path.encode("utf-8", "replace")).decode()[:200],)
                if error.path is not None
                else (),
            )
        except ArtifactError:
            error_kind = ErrorKind.ARTIFACT_INVALID
        except Exception as error:
            log.warning(
                "collect_failed %s %s",
                type(error).__name__,
                error.code if isinstance(error, DockerError) else "unknown",
            )
            error_kind = ErrorKind.CRASH
        finally:
            if extinction == "confirmed":
                interrupted = error_kind in (ErrorKind.QUOTA, ErrorKind.TIMEOUT) or (
                    outcome is not None and outcome.reason == "stopped"
                )
                if interrupted and error_kind is not None and snapshot is not None and self.unfinished:
                    try:
                        unfinished = self.unfinished(stage_input, snapshot, error_kind)
                    except Exception as error:
                        log.warning("unfinished_diff_failed %s", type(error).__name__)
                for item in (snapshot, skill_snapshot):
                    if item is not None:
                        cleanup(lambda volume=item.volume: self._remove(volume, stage_input.attempt_id))
        return StageResult(
            receipts=usage_records(usage) if usage else (),
            usage_complete=(usage.complete and (bool(usage.samples) or refusal is not None))
            if usage
            else True,
            model_called=created,
            error_kind=error_kind,
            refusal=refusal,
            unfinished=unfinished,
            cause=cause,
        )

    def _remove(self, volume: str, attempt_id: str) -> None:
        if volume in self.docker.owned("volume", attempt=attempt_id):
            self.docker.run("volume", "rm", volume)

    def _close(self, stage_input: StageInput, extinction: str, exit_code: int | None) -> None:
        with self.engine.begin() as conn:
            close_attempt(conn, stage_input.project_id, stage_input.attempt_id, extinction, exit_code)
