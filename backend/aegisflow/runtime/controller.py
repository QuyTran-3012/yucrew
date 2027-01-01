"""Ghép broker, supervisor và container thành một lượt CLI."""

import hashlib
import json
import logging
import os
import secrets
import time
from collections.abc import Callable
from pathlib import Path
from threading import Event
from typing import Annotated, Literal

from pydantic import Field

from aegisflow.contracts.base import Contract
from aegisflow.runtime.broker import Broker
from aegisflow.runtime.control_image import ControlSpec, ensure_control_image
from aegisflow.runtime.docker import Docker, DockerError
from aegisflow.runtime.driver import driver_for
from aegisflow.runtime.login import LoginLoan, LoginRejected, retire_run
from aegisflow.runtime.network import NetworkPool, ProviderRelay, RequestNetwork
from aegisflow.runtime.process import bounded_run, find, terminate
from aegisflow.runtime.profiles import BinaryIdentity, ProfileRejected, inspect_binary
from aegisflow.runtime.provider_egress import Origin, Trust
from aegisflow.runtime.sandbox import Name
from aegisflow.runtime.spool import SpoolCorrupt, replay

log = logging.getLogger("aegisflow.runtime")
_DOCKER_SILENCE_S = 15


class CliSession(Contract):
    cli: str = "claude"
    operation: Literal["check", "list_models"] = "check"
    attempt_id: Name
    request_id: Name
    generation: Annotated[int, Field(ge=1)]
    policy_epoch: Annotated[int, Field(ge=1)]
    binary: BinaryIdentity
    tools: tuple[str, ...]
    prompt: Annotated[str, Field(repr=False)]
    output_tokens: Annotated[int, Field(gt=0)] | None = None
    model: str
    effort: Literal["low", "medium", "high"] | None = None
    relay_url: str | None = None
    provider_origin: str | None = None
    api_path: str = "/v1"
    auth_style: Literal["x-api-key", "bearer"] | None = None
    proxy_url: str
    network: Name
    credential: Literal["api_key", "chatgpt", "claude_login"]
    token_path: Path | None
    data_dir: Path
    timeout_s: Annotated[float, Field(gt=0, le=3600)]

    @property
    def run_path(self) -> Path:
        short = hashlib.sha256(self.attempt_id.encode()).hexdigest()[:16]
        return self.data_dir.resolve() / "runtime" / short / "run"


class TestEndpoint(Contract):
    """Chỉ truyền trực tiếp từ mã kiểm thử, không nhận từ cấu hình."""

    origin: str
    trust: Trust
    network: str


class CliOutcome(Contract):
    exit_code: int | None
    reason: str
    extinction: Literal["confirmed", "unknown"]
    spool_path: Path
    home_path: Path


def _write(path: Path, value: dict) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as file:
        json.dump(value, file)
        file.flush()
        os.fsync(file.fileno())


def cleanup_run(docker: Docker, attempt_id: str, data_dir: Path) -> None:
    """Chỉ gọi sau khi xác nhận tiến trình của attempt đã dừng."""
    RequestNetwork.sweep_attempt(docker, attempt_id)
    short = hashlib.sha256(attempt_id.encode()).hexdigest()[:16]
    (data_dir / "runtime" / short / "run/run-token").unlink(missing_ok=True)
    retire_run(data_dir, short)


def _model_answer(line: bytes) -> bool:
    """CLI tự viết dòng assistant khi lỗi; chỉ câu của model thật mới chứng minh đăng nhập đã mới."""
    try:
        record = json.loads(line)
    except (ValueError, UnicodeError):
        return False
    if not isinstance(record, dict) or record.get("type") != "assistant" or record.get("isApiErrorMessage"):
        return False
    message = record.get("message")
    model = message.get("model") if isinstance(message, dict) else None
    return isinstance(model, str) and model not in ("", "<synthetic>")


def _find_answer(spool: Path, seen: int) -> tuple[bool, int]:
    """Đọc trong lúc hộp còn ghi: file chưa có hoặc chưa trọn thì xem lại sau, lần đọc cuối mới xét hỏng."""
    try:
        batch = replay(spool, seen)
    except (OSError, SpoolCorrupt):
        return False, seen
    found = any(frame.kind == "stdout" and _model_answer(frame.payload) for frame in batch.frames)
    return found, batch.next_seq - 1


def run_cli(
    docker: Docker,
    session: CliSession,
    broker: Broker,
    *,
    stop: Event,
    on_started: Callable[[str, str], None],
    loan: LoginLoan | None = None,
    test_endpoint: TestEndpoint | None = None,
) -> CliOutcome:
    login_kind = session.credential in ("chatgpt", "claude_login")
    if (not login_kind) != (session.token_path is not None):
        raise ProfileRejected("credential_invalid")
    if login_kind != (loan is not None) or (session.credential == "chatgpt" and session.cli != "codex"):
        raise ProfileRejected("credential_invalid")
    if loan is not None and loan.kind != session.credential:
        raise ProfileRejected("credential_invalid")
    if session.credential == "claude_login" and session.cli != "claude":
        raise ProfileRejected("credential_invalid")
    if os.getuid() == 0:
        raise ProfileRejected("root_forbidden")
    if (broker.scope.attempt_id, broker.scope.generation, broker.scope.policy_epoch) != (
        session.attempt_id,
        session.generation,
        session.policy_epoch,
    ) or tuple(sorted(session.tools)) != broker.offered_tools:
        raise ProfileRejected("broker_mismatch")
    if Path(broker.socket_path).resolve() != session.run_path / "broker.sock":
        raise ProfileRejected("broker_path_mismatch")
    run = session.run_path
    state, home = run.parent / "state", run.parent / "home"
    if session.credential == "api_key" and session.token_path is not None:
        key_file = session.token_path.resolve()
        if (
            any(key_file.is_relative_to(p.resolve()) for p in (run, state, home))
            or key_file == Path(session.binary.path).resolve()
        ):
            raise ProfileRejected("credential_invalid")
    spool = state / "run.spool"
    reason, exit_code = "docker_failed", None
    network = None
    run_token = run / "run-token"
    token_created = False
    relay_failed = False
    try:
        if loan is not None:
            loan.started()
        for directory in (run.parent.parent, run.parent, run, state, home):
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            if any(p.is_symlink() for p in (directory, *directory.parents)):
                raise ProfileRejected("directory_unsafe")
            directory.chmod(0o700)
        if loan is not None:
            if session.credential == "chatgpt":
                target = home / "codex"
                target.mkdir(mode=0o700, exist_ok=True)
                (target / "auth.json").symlink_to("/login/auth.json")
        driver = driver_for(session.cli)
        # Không dùng URL tùy ý của session để mở đường egress.
        session = session.model_copy(update={"relay_url": None})
        if session.credential == "api_key":
            origin = (test_endpoint.origin if test_endpoint else session.provider_origin) or (
                "https://api.anthropic.com" if session.cli == "claude" else "https://api.openai.com"
            )
            origin = origin.rstrip("/") + session.api_path.rstrip("/")
            prefix = Origin(origin).prefix
            token = secrets.token_urlsafe(32)
            fd = os.open(run_token, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            token_created = True
            with os.fdopen(fd, "w") as file:
                file.write(token)
            assert session.token_path is not None
            network = RequestNetwork(
                docker,
                session.request_id,
                (),
                pool=NetworkPool(),
                attempt_id=session.attempt_id,
                relay=ProviderRelay(
                    origin=origin,
                    key_file=session.token_path,
                    token=token,
                    style=session.auth_style
                    or (
                        "x-api-key"
                        if session.cli == "claude" and session.provider_origin is None
                        else "bearer"
                    ),
                    paths=driver.api_paths(prefix),
                ),
                trust=test_endpoint.trust if test_endpoint else None,
            )
            network.start()
            if test_endpoint:
                identifier = docker.owned("container", network=network._stem, role="relay")[0]
                docker.run("network", "connect", test_endpoint.network, identifier)
            assert network.relay_url is not None
            session = session.model_copy(
                update={
                    "network": network.internal,
                    "token_path": run_token,
                    "relay_url": network.relay_url
                    + (prefix if session.cli == "codex" else prefix.removesuffix("/v1")),
                    "proxy_url": "http://127.0.0.1:9",
                }
            )
        elif test_endpoint:
            session = session.model_copy(update={"relay_url": test_endpoint.origin})
        image = ensure_control_image(docker)
        driver = driver_for(session.cli)
        for name, content in driver.files(session, broker.token).items():
            _write(run / name, content)
        _write(run / "session.json", driver.session_config(session))
        spec = ControlSpec(
            install_id=docker.install_id,
            attempt_id=session.attempt_id,
            request_id=session.request_id,
            image=image,
            network=session.network,
            uid=os.getuid(),
            gid=os.getgid(),
            stop_timeout=5,
            run_dir=run,
            state_dir=state,
            home_dir=home,
            cli_path=Path(session.binary.path),
            token_path=session.token_path,
            login_dir=loan.login_dir if loan is not None else None,
        )
        broker.start()
        args = spec.argv()
        inspect_binary(
            session.binary.path, lambda _: session.binary.version, expected_sha256=session.binary.sha256
        )
        identifier = docker.run("create", "--pull", "never", *args, timeout=30).stdout.decode().strip()
        identity = next(item for item in find(docker, session.attempt_id) if item.container_id == identifier)
        on_started(identity.container_id, identity.started_at)
        docker.run("start", identifier, timeout=30)
        deadline = time.monotonic() + session.timeout_s + 5
        answered = time.monotonic()
        answer_seq = 0
        model_answered = False
        while True:
            if stop.is_set():
                reason = "stopped"
                break
            if time.monotonic() >= deadline:
                reason = "timeout"
                break
            try:
                result = bounded_run(docker, "inspect", "--format", "{{json .State}}", identifier, timeout=1)
            except DockerError:
                # Docker bận trong chốc lát không phải lý do bỏ cả lượt chạy.
                if time.monotonic() - answered > _DOCKER_SILENCE_S:
                    raise
                stop.wait(0.2)
                continue
            answered = time.monotonic()
            status = json.loads(result.stdout)
            if not status["Running"]:
                reason = "exited"
                exit_code = status["ExitCode"]
                break
            if loan is not None and session.credential == "claude_login" and not model_answered:
                model_answered, answer_seq = _find_answer(spool, answer_seq)
                if model_answered:
                    loan.model_answered()
            stop.wait(0.2)
    except ProfileRejected:
        raise
    except DockerError as error:
        reason = error.code
    except Exception as error:
        log.warning("controller_failed %s", type(error).__name__)
        reason = "controller_failed"
    finally:
        # Dừng sandbox trước thì lệnh đang chạy trong broker mới kết thúc.
        try:
            receipt = terminate(docker, session.attempt_id, 20)
        finally:
            try:
                broker.stop()
            finally:
                try:
                    if network is not None:
                        network.close()
                except Exception as error:
                    relay_failed = True
                    log.warning("relay_cleanup_failed %s", type(error).__name__)
                finally:
                    if token_created:
                        run_token.unlink(missing_ok=True)
        if loan is not None and receipt.extinction == "confirmed":
            try:
                loan.finished()
            except LoginRejected as error:
                log.warning("login_return_failed %s", error.code)
            except OSError as error:
                # Marker còn nguyên nên lượt sau vẫn lấy lại được đăng nhập.
                log.warning("login_return_failed %s", type(error).__name__)
    if spool.exists():
        try:
            for frame in replay(spool, 0).frames:
                if frame.kind == "exit":
                    record = json.loads(frame.payload)
                    exit_code = record["exit_code"]
                    reason = record["reason"]
        except Exception:
            reason = "spool_failed"
    return CliOutcome(
        exit_code=exit_code,
        reason=reason,
        extinction="unknown" if relay_failed else receipt.extinction,
        spool_path=spool,
        home_path=home,
    )
