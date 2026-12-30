"""Tiến trình đầu tiên trong container điều khiển."""

import importlib.util
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

try:
    from aegisflow.runtime.spool import SpoolHeader, SpoolWriter
except ModuleNotFoundError:
    spec = importlib.util.spec_from_file_location("spool", Path(__file__).with_name("spool.py"))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["spool"] = module
    spec.loader.exec_module(module)
    SpoolHeader, SpoolWriter = module.SpoolHeader, module.SpoolWriter


class LoginSecrets:
    def __init__(self, path: str | None):
        self.path = Path(path) if path else None
        self.identity = None
        self.secrets: set[bytes] = set()
        self.lock = threading.Lock()
        self.values()

    def values(self) -> tuple[bytes, ...]:
        with self.lock:
            if self.path is not None:
                try:
                    stat = self.path.stat()
                    identity = (stat.st_ino, stat.st_mtime_ns)
                    if identity != self.identity:
                        tokens = json.loads(self.path.read_text())["tokens"]
                        for key in ("id_token", "access_token", "refresh_token"):
                            value = tokens.get(key)
                            if isinstance(value, str) and value:
                                self.secrets.add(value.encode())
                        self.identity = identity
                except (OSError, ValueError, KeyError, TypeError):
                    pass
            return tuple(self.secrets)


def check_tools(line: bytes, expected: tuple[str, ...]) -> bool | None:
    try:
        obj = json.loads(line)
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(obj, dict):
        return None
    if obj.get("type") == "assistant":
        return False
    if obj.get("type") == "system" and obj.get("subtype") == "init":
        tools = obj.get("tools")
        return (
            isinstance(tools, list)
            and all(isinstance(x, str) for x in tools)
            and sorted(tools) == sorted(expected)
        )
    return None


def relay(port: int) -> socket.socket:
    listener = socket.socket()
    listener.bind(("127.0.0.1", port))
    listener.listen(32)
    slots = threading.BoundedSemaphore(32)

    def connection(client: socket.socket) -> None:
        try:
            with client, socket.socket(socket.AF_UNIX) as peer:
                peer.connect("/run/aegis/broker.sock")

                def copy(src: socket.socket, dst: socket.socket) -> None:
                    try:
                        while data := src.recv(65536):
                            dst.sendall(data)
                    except OSError:
                        pass
                    finally:
                        try:
                            dst.shutdown(socket.SHUT_WR)
                        except OSError:
                            pass

                thread = threading.Thread(target=copy, args=(client, peer), daemon=True)
                thread.start()
                copy(peer, client)
                thread.join()
        except OSError:
            pass
        finally:
            slots.release()

    def accept() -> None:
        while True:
            try:
                client, _ = listener.accept()
            except OSError:
                return
            if not slots.acquire(blocking=False):
                client.close()
                continue
            threading.Thread(target=connection, args=(client,), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()
    return listener


def processes() -> list[int]:
    result = []
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit() and int(entry.name) != os.getpid():
            try:
                if (entry / "stat").read_text().rsplit(")", 1)[1].split()[0] != "Z":
                    result.append(int(entry.name))
            except (OSError, IndexError):
                pass
    return result


def main() -> None:
    config = json.loads(Path("/run/aegis/session.json").read_text())
    writer = SpoolWriter("/state/run.spool", SpoolHeader(**config["header"]), max_bytes=config["max_bytes"])
    prompt = config["prompt"].encode()
    env = dict(config["env"])
    secret = b""
    if config["secret_env"] is not None:
        secret = Path("/run/secret/token").read_bytes().removesuffix(b"\n")
        env[config["secret_env"]] = secret.decode()
    if config.get("create_dir"):
        Path(config["create_dir"]).mkdir(mode=0o700, exist_ok=True)
    broker_secret = b""
    if config.get("broker_token_file"):
        broker_secret = json.loads(Path(config["broker_token_file"]).read_text())["token"].encode()
        env["AEGIS_BROKER_TOKEN"] = broker_secret.decode()
    login_secrets = LoginSecrets(config.get("login_file"))
    listener = relay(config["relay_port"])
    lock = threading.Lock()
    mismatch = threading.Event()
    expected = config["expected_tools"]
    # Codex không in danh sách công cụ; giá trị thiếu hay lạ thì dừng, không bỏ qua phép kiểm.
    check = config.get("tool_check")
    verified = False
    stopped = False

    def stop(_signum: int, _frame: object) -> None:
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGTERM, stop)
    if check not in ("claude_init", "none"):
        writer.append(
            "exit",
            json.dumps(
                {"exit_code": None, "signal": None, "reason": "tools_mismatch", "survivors": [0, 0]}
            ).encode(),
        )
        listener.close()
        return
    try:
        child = subprocess.Popen(
            config["argv"],
            cwd=config["cwd"],
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
    except OSError:
        writer.append(
            "exit",
            json.dumps(
                {"exit_code": None, "signal": None, "reason": "spawn_failed", "survivors": [0, 0]}
            ).encode(),
        )
        listener.close()
        return

    def feed() -> None:
        try:
            assert child.stdin is not None
            with child.stdin:
                child.stdin.write(prompt)
        except (BrokenPipeError, OSError):
            pass

    def drain(pipe, kind: str) -> None:
        nonlocal verified
        pending = b""
        while True:
            chunk = os.read(pipe.fileno(), 65536)
            forbidden = tuple(value for value in (secret, broker_secret, *login_secrets.values()) if value)
            keep = max((len(x) for x in forbidden), default=1) - 1
            pending += chunk
            # Tối đa phần chờ (1 MiB + keep) và một lần đọc 64 KiB.
            lines = []
            while b"\n" in pending or len(pending) > 1048576 + keep or (not chunk and pending):
                newline = pending.find(b"\n")
                size = min(newline + 1 if newline >= 0 else len(pending) - (keep if chunk else 0), 1048576)
                if size <= 0:
                    break
                # Không cắt giữa dữ liệu cần che; chỉ tìm chỗ vắt qua điểm cắt, không quét hết phần chờ.
                for value in forbidden:
                    pos = pending.find(value, max(0, size - len(value) + 1), size + len(value) - 1)
                    if 0 <= pos < size < pos + len(value):
                        size = pos
                if not size:
                    break
                line, pending = pending[:size], pending[size:]
                if kind == "stdout" and check == "claude_init" and expected is not None and not verified:
                    verdict = check_tools(line, tuple(expected))
                    if verdict is False:
                        mismatch.set()
                    elif verdict is True:
                        verified = True
                for value in forbidden:
                    line = line.replace(value, b"[redacted]")
                lines.append(line)
            if lines:
                with lock:
                    writer.append_many(kind, tuple(lines))
            if not chunk:
                break

    threading.Thread(target=feed, daemon=True).start()
    threads = [
        threading.Thread(target=drain, args=(pipe, kind), daemon=True)
        for pipe, kind in ((child.stdout, "stdout"), (child.stderr, "stderr"))
    ]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + config["timeout_s"]
    reason = "exited"
    while child.poll() is None:
        if stopped or mismatch.is_set() or time.monotonic() >= deadline:
            reason = "stopped" if stopped else "tools_mismatch" if mismatch.is_set() else "timeout"
            try:
                os.killpg(child.pid, signal.SIGKILL if reason == "tools_mismatch" else signal.SIGINT)
            except ProcessLookupError:
                pass
            if reason != "tools_mismatch":
                try:
                    child.wait(timeout=config["grace_s"])
                except subprocess.TimeoutExpired:
                    pass
            break
        try:
            while True:
                orphan = os.waitid(os.P_ALL, 0, os.WEXITED | os.WNOHANG | os.WNOWAIT)
                if orphan is None or orphan.si_pid == child.pid:
                    break
                os.waitpid(orphan.si_pid, 0)
        except ChildProcessError:
            pass
        time.sleep(0.01)
    if mismatch.is_set() and reason == "exited":
        reason = "tools_mismatch"
    before = processes()
    for pid in before:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    child.wait()
    for thread in threads:
        thread.join(timeout=10)
    end = time.monotonic() + 1
    while time.monotonic() < end:
        try:
            while os.waitpid(-1, os.WNOHANG)[0]:
                pass
        except ChildProcessError:
            pass
        if not processes():
            break
        time.sleep(0.01)
    code = child.returncode
    with lock:
        writer.append(
            "exit",
            json.dumps(
                {
                    "exit_code": code if code >= 0 else None,
                    "signal": -code if code < 0 else None,
                    "reason": reason,
                    "survivors": [len(before), len(processes())],
                }
            ).encode(),
        )
    listener.close()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit(1)
