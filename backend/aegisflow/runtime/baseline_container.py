"""Đo supervisor trong container điều khiển thật."""

import json
import os
import time
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from aegisflow.runtime.baseline import Sample
from aegisflow.runtime.control_image import ControlSpec, ensure_control_image
from aegisflow.runtime.docker import Docker
from aegisflow.runtime.spool import replay


def container_scenario(root: Path, name: str, *, quick: bool, docker: Docker | None = None) -> Sample:
    docker = docker or Docker(uuid4().hex)
    root.mkdir(parents=True, mode=0o700)
    root = root.resolve()
    run, state, home = (root / n for n in ("run", "state", "home"))
    for directory in (run, state, home):
        directory.mkdir()
    secrets = tuple(("value-" + uuid4().hex).encode() for _ in range(3))
    (run / "login.json").write_text(
        json.dumps(
            {
                "tokens": dict(
                    zip(
                        ("id_token", "access_token", "refresh_token"),
                        (s.decode() for s in secrets),
                        strict=True,
                    )
                )
            }
        )
    )
    line_size = int(name.split("_")[1]) if name.startswith("drain_") else 0
    # Mỗi dòng một lần fsync: 64 MB dòng ngắn sẽ vượt thời hạn của lượt chạy, 4 MB đã đủ để đo tốc độ.
    full = 4 * 1024 * 1024 if line_size < 1024 else 64 * 1024 * 1024
    total = (65536 if quick else full) if line_size else 0
    lines = total // line_size if line_size else 0
    normal = b"x" * (line_size - 1) + b"\n" if line_size else b""
    special = (b" ".join(secrets)).ljust(line_size - 1, b"x") + b"\n" if line_size else b""
    payload = b"".join(special if i % 100 == 0 else normal for i in range(lines))
    (run / "payload").write_bytes(payload)
    script = """#!/usr/bin/env python3
import os, signal, time
if MODE.startswith("drain"): time.sleep(0.3)
print(time.time_ns(), flush=True)
if MODE == "stop":
    pid = os.fork()
    if pid == 0:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        while True: time.sleep(1)
    time.sleep(0.1)
if MODE.startswith("drain"):
    data = open("/run/aegis/payload", "rb").read()
    os.write(1, data)
print(time.time_ns(), flush=True)
""".replace("MODE", repr(name))
    cli = root / "cli"
    cli.write_text(script)
    cli.chmod(0o755)
    config = dict(
        argv=["/opt/cli/cli"],
        env={"PATH": "/usr/local/bin:/usr/bin:/bin"},
        cwd="/home/agent",
        prompt="x",
        secret_env=None,
        expected_tools=None,
        tool_check="none",
        relay_port=9988,
        timeout_s=300,
        grace_s=1,
        login_file="/run/aegis/login.json",
        header=dict(attempt_id="a", generation=1, policy_epoch=1, controller_id="c"),
        max_bytes=max(1048576, total * 3),
    )
    (run / "session.json").write_text(json.dumps(config))
    image = ensure_control_image(docker)
    spec = ControlSpec(
        install_id=docker.install_id,
        attempt_id="a",
        request_id="r",
        image=image,
        network="none",
        uid=os.getuid(),
        gid=os.getgid(),
        stop_timeout=5,
        run_dir=run,
        state_dir=state,
        home_dir=home,
        cli_path=cli,
    )
    identifier = None
    result = Sample(code="measurement_failed")
    try:
        identifier = docker.run("create", "--pull", "never", *spec.argv()).stdout.decode().strip()
        docker.run("start", identifier)
        rss = None
        deadline = time.monotonic() + 320
        while True:
            status = json.loads(docker.run("inspect", "--format", "{{json .State}}", identifier).stdout)
            pid = status["Pid"]
            if pid and line_size:
                try:
                    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
                        if line.startswith("VmHWM:"):
                            rss = int(line.split()[1]) * 1024
                except (OSError, ValueError):
                    pass
            if not status["Running"]:
                break
            if time.monotonic() > deadline:
                raise TimeoutError
            time.sleep(0.05)
        spool = state / "run.spool"
        batch = replay(spool, 0)
        output = b"".join(f.payload for f in batch.frames if f.kind == "stdout")
        exits = [json.loads(f.payload) for f in batch.frames if f.kind == "exit"]
        first, _, last = output.partition(b"\n")
        last_line = last.rstrip(b"\n").rsplit(b"\n", 1)[-1]
        expected = payload
        for secret in secrets:
            expected = expected.replace(secret, b"[redacted]")
        expected_size = len(expected) + len(first) + len(last_line) + 2
        raw = spool.read_bytes()
        if (
            batch.torn
            or len(output) != expected_size
            or any(s in raw for s in secrets)
            or len(exits) != 1
            or exits[0]["exit_code"] != 0
            or status["ExitCode"] != 0
        ):
            result = Sample(code="verification_failed")
        elif line_size and rss is None:
            result = Sample(code="rss_unavailable")
        else:

            def timestamp(value: str) -> float:
                return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()

            start = int(first) / 1e9
            end = int(last_line) / 1e9
            seconds = (
                start - timestamp(status["StartedAt"])
                if name == "startup"
                else timestamp(status["FinishedAt"]) - (end if name == "stop" else start)
            )
            result = Sample(
                seconds=seconds, bytes=len(payload) + len(first) + len(last_line) + 2, peak_rss=rss
            )
    finally:
        if identifier is not None:
            docker.run("rm", "-f", identifier)
        if docker.owned("container"):
            result = Sample(code="cleanup_failed")
    return result
