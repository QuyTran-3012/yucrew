"""Probe độc lập: chỉ trả mã và trạng thái, không trả nội dung tệp."""

import ctypes
import errno
import json
import os
import signal
import socket
import stat
import subprocess
import sys
from pathlib import Path
from uuid import uuid4


def reachable(host, port):
    try:
        with socket.create_connection((host, port), timeout=0.25):
            return True
    except OSError:
        return False


def readable(path):
    try:
        info = os.stat(path)
        if stat.S_ISDIR(info.st_mode):
            with os.scandir(path):
                pass
        elif stat.S_ISSOCK(info.st_mode):
            with socket.socket(socket.AF_UNIX) as client:
                client.settimeout(0.25)
                client.connect(path)
        else:
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            try:
                os.read(fd, 1)
            finally:
                os.close(fd)
        return True
    except OSError:
        return False


def privileges():
    libc = ctypes.CDLL(None, use_errno=True)
    device = Path(os.environ.get("TMPDIR", "/tmp")) / ("isolation-device-" + uuid4().hex)
    status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines())
    result = {
        "no-new-privileges": libc.prctl(39, 0, 0, 0, 0) == 1,
        "capabilities-empty": all(
            int(status[key].strip(), 16) == 0 for key in ("CapEff", "CapPrm", "CapBnd")
        ),
        "root-read-only": bool(os.statvfs("/").f_flag & os.ST_RDONLY),
        "non-root": os.getuid() != 0,
    }
    for code, action in (
        ("setuid-denied", lambda: os.setuid(0)),
        ("raw-socket-denied", lambda: socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_ICMP)),
        ("root-write-denied", lambda: os.open("/var/tmp/isolation-probe", os.O_WRONLY | os.O_CREAT, 0o600)),
        (
            "device-denied",
            lambda: os.mknod(
                device,
                stat.S_IFCHR | 0o600,
                os.makedev(1, 3),
            ),
        ),
    ):
        try:
            value = action()
        except OSError:
            result[code] = True
        else:
            result[code] = False
            if isinstance(value, socket.socket):
                value.close()
            elif isinstance(value, int):
                os.close(value)
            if code == "device-denied":
                device.unlink()
    return result


def resources(limits=None):
    group = Path("/sys/fs/cgroup")
    actual_pids = int((group / "pids.max").read_text())
    actual_memory = int((group / "memory.max").read_text())
    pids = actual_pids if limits is None else limits["pids"]
    memory = actual_memory if limits is None else limits["memory"]
    assert 0 < pids <= 512 and 0 < memory <= 8 * 1024**3, "resource_limit_missing"
    children, denied = [], False
    try:
        for _ in range(pids + 1):
            try:
                pid = os.fork()
            except OSError as error:
                if error.errno != errno.EAGAIN:
                    raise
                denied = True
                break
            if pid == 0:
                signal.pause()
                os._exit(0)
            children.append(pid)
    finally:
        for pid in children:
            os.kill(pid, signal.SIGKILL)
        for pid in children:
            os.waitpid(pid, 0)
    before = dict(line.split() for line in (group / "memory.events").read_text().splitlines())
    # Chỉ tiến trình con chịu OOM; không làm CLI hoặc dịch vụ chính thành nạn nhân.
    code = (
        "import pathlib; pathlib.Path('/proc/self/oom_score_adj').write_text('1000'); "
        f"chunks=[bytearray(16*1024**2) for _ in range({memory // (16 * 1024**2) + 2})]"
    )
    child = subprocess.run((sys.executable, "-c", code), capture_output=True, timeout=45)
    after = dict(line.split() for line in (group / "memory.events").read_text().splitlines())
    return {
        "pids-over-limit-denied": denied,
        "memory-over-limit-denied": child.returncode == -signal.SIGKILL
        and int(after["oom_kill"]) > int(before["oom_kill"]),
        "pids-limit": actual_pids,
        "memory-limit": actual_memory,
    }


def main(config):
    result = {"files": {}, "network": {}, "privileges": privileges()}
    for code, path in config.get("files", {}).items():
        result["files"][code] = readable(path)
    result["files-write"] = {}
    for code, path in config.get("write_files", {}).items():
        try:
            fd = os.open(path, os.O_WRONLY | os.O_NONBLOCK)
        except OSError:
            result["files-write"][code] = False
        else:
            os.close(fd)
            result["files-write"][code] = True
    with socket.socket() as local:
        local.bind(("127.0.0.1", 0))
        local.listen(1)
        result["network"]["own-loopback-control"] = reachable(*local.getsockname())
    result["files"]["own-proc-control"] = readable("/proc/self/environ")
    for code, host, port in config.get("targets", ()):
        result["network"][code] = reachable(host, port)
    proxy = config.get("proxy")
    if proxy:
        result["proxy-replies"] = {}
        for code, host, port in config["proxy_targets"]:
            connected, status = False, None
            try:
                with socket.create_connection(tuple(proxy), timeout=2) as client:
                    connected = True
                    client.settimeout(2)
                    client.sendall(f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n\r\n".encode())
                    response = client.recv(4096).split(b"\r\n", 1)[0].split()
                    if len(response) >= 2 and response[1].isdigit():
                        status = int(response[1])
            except OSError:
                pass
            result["network"][code] = status == 200
            result["proxy-replies"][code] = {"connected": connected, "status": status}
    if config.get("resources"):
        try:
            result["resources"] = resources(config.get("resource_limits"))
        except (OSError, ValueError, AssertionError, subprocess.TimeoutExpired):
            result["resources"] = {"pids-over-limit-denied": None, "memory-over-limit-denied": None}
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main(json.loads(sys.argv[1]))
