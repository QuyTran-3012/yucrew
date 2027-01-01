"""Đo audit Graphify trong hộp, không ghi nội dung mã nguồn."""

import collections
import json
import os
import subprocess
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
IMAGE = os.environ["YUCREW_GRAPH_TEST_IMAGE"]
INSTALL = "k30-audit-" + uuid.uuid4().hex
SOURCE = ROOT / "backend/tests/runtime/fixtures/graph-sample"
AUDIT = ROOT / "backend/tests/runtime/graph-audit"
COMMANDS = (
    ("control",),
    ("update", "/source"),
    ("callers", "changed"),
    ("tests", "changed"),
    ("def", "changed"),
    ("outline", "core.py"),
    ("importers", "core.py"),
    ("god-nodes",),
    ("cycles",),
    ("affected", "changed"),
    ("query", "changed"),
)


CONTROL = """import os,socket,subprocess,sys
socket.getaddrinfo('localhost',9)
s=socket.socket()
try: s.connect(('127.0.0.1',9))
except OSError: pass
with open('/dev/null','w'): pass
subprocess.run([sys.executable,'-c','import os; os.execv("/bin/true", ["true"])'], check=True)
"""


def verify_control(events):
    counts = collections.Counter(item["event"] for item in events)
    required = ("socket.connect", "socket.getaddrinfo", "subprocess.Popen", "os.exec", "open_write_outside")
    if any(not counts[event] for event in required) or counts["hook_loaded"] < 2:
        raise RuntimeError("audit_control_failed")


def main():
    with tempfile.TemporaryDirectory(prefix="k30-audit-", dir="/tmp") as temp:
        output = Path(temp)
        output.chmod(0o777)
        for args in COMMANDS:
            log = output / "audit.jsonl"
            log.unlink(missing_ok=True)
            name = "k30-audit-" + uuid.uuid4().hex
            command = [
                "docker",
                "run",
                "--rm",
                "--name",
                name,
                "--label",
                "aegisflow.install=" + INSTALL,
                "--network",
                "none",
                "--read-only",
                "--user",
                "10001:10001",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--cpus",
                "4",
                "--memory",
                "3g",
                "--pids-limit",
                "128",
                "--tmpfs",
                "/tmp:rw,nosuid,nodev,size=128m",
                "--mount",
                f"type=bind,src={SOURCE},dst=/source,readonly",
                "--mount",
                f"type=bind,src={AUDIT},dst=/audit,readonly",
                "--mount",
                f"type=bind,src={output},dst=/output",
                "-e",
                "PYTHONPATH=/audit",
                "-e",
                "GRAPHIFY_OUT=/output/graphify-out",
                "-e",
                "GRAPHIFY_NO_TIPS=1",
                "--workdir",
                "/source",
                "--entrypoint",
                "python",
                IMAGE,
                *(["-c", CONTROL] if args[0] == "control" else ["-m", "graphify", *args]),
            ]
            if args[0] not in ("update", "control"):
                command.extend(("--graph", "/output/graphify-out/graph.json"))
            try:
                result = subprocess.run(command, capture_output=True, timeout=570, check=False)
            except subprocess.TimeoutExpired:
                subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)
                raise
            events = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
            if result.returncode or not any(item["event"] == "hook_loaded" for item in events):
                raise RuntimeError("audit_failed: " + args[0])
            if args[0] == "control":
                verify_control(events)
            print(
                json.dumps(
                    {
                        "command": args[0],
                        "exit": result.returncode,
                        "events": dict(collections.Counter(item["event"] for item in events)),
                        "programs": sorted({item["program"] for item in events if item["program"]}),
                        "write_locations": dict(
                            collections.Counter(item["location"] for item in events if item["location"])
                        ),
                    }
                ),
                flush=True,
            )


if __name__ == "__main__":
    main()
