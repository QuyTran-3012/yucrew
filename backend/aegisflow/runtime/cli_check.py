"""Kiểm tra model qua CLI và thu hồi lượt kiểm tra bị bỏ dở."""

import fcntl
import hashlib
import json
import logging
import os
import re
import shutil
from contextlib import contextmanager
from pathlib import Path
from threading import Event
from typing import Literal
from uuid import uuid4

from aegisflow.contracts.base import Contract
from aegisflow.runtime.broker import Broker, BrokerScope
from aegisflow.runtime.cleanup import marked_runs
from aegisflow.runtime.controller import CliSession, TestEndpoint, cleanup_run, run_cli
from aegisflow.runtime.docker import Docker
from aegisflow.runtime.driver import driver_for
from aegisflow.runtime.login import LoginLoan
from aegisflow.runtime.network import Allow, NetworkPool, RequestNetwork
from aegisflow.runtime.process import terminate
from aegisflow.runtime.profiles import BinaryIdentity
from aegisflow.runtime.spool import replay

log = logging.getLogger("aegisflow.runtime")
_PATTERN = re.compile(r"check[0-9a-f]{32}\Z")


class CliCheck(Contract):
    code: Literal["ok", "key", "quota", "model_missing", "protocol", "timeout"]


class CliModels(Contract):
    code: Literal["ok", "list_unreadable"]
    models: tuple[str, ...] = ()


def parse_model_list(raw: bytes, secret: str | None = None) -> tuple[str, ...] | None:
    if len(raw) > 2 * 1024 * 1024:
        return None
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeError, RecursionError):
        return None
    if not isinstance(value, dict) or not isinstance(value.get("models"), list):
        return None
    names: list[str] = []
    for item in value["models"][:500]:
        if not isinstance(item, dict) or not isinstance(item.get("slug"), str):
            return None
        name = item["slug"]
        if (
            isinstance(name, str)
            and 0 < len(name) <= 200
            and name.isprintable()
            and (not secret or secret not in name)
            and "[redacted]" not in name
            and name not in names
        ):
            names.append(name)
    return tuple(names)


def _classify_list(outcome) -> CliModels:
    try:
        if outcome.reason != "exited" or outcome.exit_code != 0 or outcome.extinction != "confirmed":
            return CliModels(code="list_unreadable")
        if outcome.spool_path.stat().st_size > 2 * 1024 * 1024 + 65536:
            return CliModels(code="list_unreadable")
        batch = replay(outcome.spool_path, 0)
        if batch.torn or any(
            frame.kind == "stderr" and frame.payload == b"[spool truncated]" for frame in batch.frames
        ):
            return CliModels(code="list_unreadable")
        chunks = [frame.payload for frame in batch.frames if frame.kind == "stdout"]
        if sum(map(len, chunks)) > 2 * 1024 * 1024:
            return CliModels(code="list_unreadable")
        names = parse_model_list(b"".join(chunks))
        return CliModels(code="ok", models=names) if names is not None else CliModels(code="list_unreadable")
    except Exception:
        return CliModels(code="list_unreadable")


class _Deny:
    def read_file(self, path):
        raise ValueError("invalid_path")

    def write_file(self, path, content):
        raise ValueError("invalid_path")

    def run(self, argv, timeout_s, cwd="/workspace", env=None):
        raise ValueError("refused")


def _deny_rebind(_):
    raise ValueError("refused")


@contextmanager
def _network(docker, check_id, driver, credential):
    net = RequestNetwork(
        docker,
        check_id,
        tuple(Allow(host=host, port=443) for host in driver.hosts(credential)),
        pool=NetworkPool(),
    )
    try:
        yield net.start()
    finally:
        net.close()


@contextmanager
def _root_lock(root):
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def run_id(check_id):
    return hashlib.sha256(check_id.encode()).hexdigest()[:16]


def _run_dir(data_dir, check_id):
    return data_dir / "runtime" / run_id(check_id)


def _clean(action, code):
    try:
        action()
    except Exception:
        log.warning("%s", code)
        return False
    return True


def _classify(outcome, driver, cli):
    if outcome.reason == "timeout":
        return CliCheck(code="timeout")
    try:
        batch = replay(outcome.spool_path, 0)
        if batch.torn:
            return CliCheck(code="protocol")
        stdout = b"".join(frame.payload for frame in batch.frames if frame.kind == "stdout")
        refusal = driver.refusal(stdout)
        if refusal:
            if refusal.kind == "auth":
                return CliCheck(code="key")
            if refusal.kind == "quota":
                return CliCheck(code="quota")
            if refusal.kind == "model":
                return CliCheck(code="model_missing")
            return CliCheck(code="protocol")
        if outcome.reason != "exited" or outcome.exit_code != 0 or outcome.extinction != "confirmed":
            return CliCheck(code="protocol")
        if cli == "claude":
            results = []
            for line in stdout.splitlines():
                try:
                    event = json.loads(line)
                except (ValueError, UnicodeDecodeError):
                    continue
                if isinstance(event, dict) and event.get("type") == "result":
                    results.append(event)
            if not results or results[-1].get("is_error") is not False:
                return CliCheck(code="protocol")
        elif cli == "codex":
            answered = False
            for line in stdout.splitlines():
                try:
                    event = json.loads(line)
                except (ValueError, UnicodeDecodeError):
                    continue
                item = event.get("item") if isinstance(event, dict) else None
                if (
                    isinstance(event, dict)
                    and event.get("type") == "item.completed"
                    and isinstance(item, dict)
                    and item.get("type") == "agent_message"
                    and isinstance(item.get("text"), str)
                    and item["text"].strip()
                ):
                    answered = True
            if not answered:
                return CliCheck(code="protocol")
        return CliCheck(code="ok")
    except Exception:
        return CliCheck(code="protocol")


def ask_model(
    docker: Docker,
    data_dir: Path,
    *,
    cli: str,
    binary: BinaryIdentity,
    credential: Literal["api_key", "chatgpt", "claude_login"],
    model: str,
    stop: Event,
    timeout_s: float,
    secret: bytes | None = None,
    loan: LoginLoan | None = None,
    check_id: str | None = None,
    test_endpoint: TestEndpoint | None = None,
    network=None,
    operation: Literal["check", "list_models"] = "check",
) -> CliCheck | CliModels:
    return run_isolated(
        docker,
        data_dir,
        cli=cli,
        binary=binary,
        credential=credential,
        model=model,
        stop=stop,
        timeout_s=timeout_s,
        secret=secret,
        loan=loan,
        check_id=check_id,
        test_endpoint=test_endpoint,
        network=network,
        operation=operation,
        prompt="" if operation == "list_models" else "Reply with the single word OK. Do not use any tool.",
        classify=lambda outcome, driver, _: (
            _classify_list(outcome) if operation == "list_models" else _classify(outcome, driver, cli)
        ),
        failed=lambda *_: (
            CliModels(code="list_unreadable") if operation == "list_models" else CliCheck(code="protocol")
        ),
    )


def run_isolated(
    docker,
    data_dir,
    *,
    cli,
    binary,
    credential,
    model,
    stop,
    timeout_s,
    prompt,
    classify,
    failed,
    secret=None,
    loan=None,
    check_id=None,
    test_endpoint=None,
    network=None,
    operation: Literal["check", "list_models"] = "check",
    stop_before_start=False,
    output_tokens=None,
):
    """Dùng chung hộp không có repository và dấu quét của lượt kiểm."""
    check_id = check_id or "check" + uuid4().hex
    if not _PATTERN.fullmatch(check_id):
        return failed(False, "protocol")
    folder = data_dir / "runtime" / "checks" / check_id
    lock = None
    confirmed = False
    created = False
    invoked = False
    attempted_tool = False

    def receipt(*_):
        nonlocal attempted_tool
        attempted_tool = True

    try:
        if stop_before_start and stop.is_set():
            return failed(False, "stopped")
        folder.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with _root_lock(folder.parent):
            folder.mkdir(mode=0o700, exist_ok=False)
            created = True
            lock = os.open(folder / "lock", os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            fcntl.flock(lock, fcntl.LOCK_EX)
        token = None
        if secret is not None:
            token = folder / "token"
            fd = os.open(token, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "wb") as file:
                file.write(secret)
        driver = driver_for(cli)
        with network(check_id) if network else _network(docker, check_id, driver, credential) as net:
            socket_path = str(_run_dir(data_dir, check_id).resolve() / "run" / "broker.sock")
            if len(os.fsencode(socket_path)) > 100:
                socket_path = os.path.relpath(socket_path)
            broker = Broker(
                _Deny(),
                socket_path=socket_path,
                scope=BrokerScope(check_id, 1, 1),
                allow_write=False,
                commands=None,
                rebind=_deny_rebind,
                epoch_now=lambda: 1,
                on_receipt=receipt,
                outputs=None,
            )
            session = CliSession(
                cli=cli,
                operation=operation,
                attempt_id=check_id,
                request_id=check_id,
                generation=1,
                policy_epoch=1,
                binary=binary,
                tools=broker.offered_tools,
                prompt=prompt,
                output_tokens=output_tokens,
                model=model,
                proxy_url=net.proxy_url or "http://127.0.0.1:9",
                network=net.internal,
                credential=credential,
                token_path=token,
                data_dir=data_dir,
                timeout_s=timeout_s,
            )
            if stop_before_start and stop.is_set():
                confirmed = True
                return failed(False, "stopped")
            invoked = True
            outcome = run_cli(
                docker,
                session,
                broker,
                stop=stop,
                on_started=lambda *_: None,
                loan=loan,
                test_endpoint=test_endpoint,
            )
            confirmed = outcome.extinction == "confirmed"
            return classify(outcome, driver, attempted_tool)
    except Exception as error:
        confirmed = confirmed or not invoked
        log.warning("cli_check_failed %s", getattr(error, "code", type(error).__name__))
        return failed(invoked, "protocol")
    finally:
        if created:
            _clean(lambda: (folder / "token").unlink(missing_ok=True), "check_token_cleanup_failed")
            if confirmed:
                # Thư mục đánh dấu đi sau cùng: còn sót gì thì lượt quét sau vẫn tìm được.
                done = _clean(lambda: cleanup_run(docker, check_id, data_dir), "check_cleanup_failed")
                if run_id(check_id) not in marked_runs(data_dir):
                    run_dir = _run_dir(data_dir, check_id)
                    if run_dir.exists():
                        done &= _clean(lambda: shutil.rmtree(run_dir), "check_run_cleanup_failed")
                    if done:
                        _clean(lambda: shutil.rmtree(folder), "check_folder_cleanup_failed")
        if lock is not None:
            os.close(lock)


def sweep_checks(docker: Docker, data_dir: Path) -> int:
    root = data_dir / "runtime" / "checks"
    if not root.exists() or root.is_symlink():
        return 0
    count = 0
    for folder in root.iterdir():
        if not _PATTERN.fullmatch(folder.name) or folder.is_symlink() or not folder.is_dir():
            continue
        lock = None
        try:
            with _root_lock(root):
                if folder.is_symlink() or not folder.is_dir():
                    continue
                lock = os.open(folder / "lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            (folder / "token").unlink(missing_ok=True)
            if terminate(docker, folder.name, 20).extinction != "confirmed":
                continue
            RequestNetwork.sweep(docker, folder.name)
            cleanup_run(docker, folder.name, data_dir)
            if run_id(folder.name) in marked_runs(data_dir):
                continue
            run_dir = _run_dir(data_dir, folder.name)
            if run_dir.exists():
                shutil.rmtree(run_dir)
            shutil.rmtree(folder)
            count += 1
        except BlockingIOError:
            continue
        except Exception:
            log.warning("check_sweep_failed")
        finally:
            if lock is not None:
                os.close(lock)
    return count
