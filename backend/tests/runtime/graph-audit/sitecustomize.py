"""Ghi sự kiện audit vào output; nạp lại ở tiến trình Python con."""

import json
import os
import sys

os.umask(0)
_busy = False


def audit(event, args):
    global _busy
    if _busy:
        return
    kind = None
    program = None
    location = None
    if event in ("socket.connect", "socket.getaddrinfo", "subprocess.Popen") or event.startswith("os.exec"):
        kind = event
        if event == "subprocess.Popen" or event.startswith("os.exec"):
            program = os.path.basename(os.fsdecode(args[0]))
    elif event == "open" and len(args) >= 3:
        path, mode, flags = args[:3]
        writing = (isinstance(mode, str) and any(c in mode for c in "wax+")) or (
            isinstance(flags, int)
            and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)
        )
        if writing and isinstance(path, (str, bytes, os.PathLike)):
            absolute = os.path.abspath(os.fsdecode(path))
            if not any(absolute == root or absolute.startswith(root + "/") for root in ("/output", "/tmp")):
                kind = "open_write_outside"
                location = (
                    "dev-null"
                    if absolute == "/dev/null"
                    else "source"
                    if absolute == "/source" or absolute.startswith("/source/")
                    else "other"
                )
    if kind:
        _busy = True
        try:
            fd = os.open("/output/audit.jsonl", os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o666)
            try:
                os.write(
                    fd,
                    (json.dumps({"event": kind, "program": program, "location": location}) + "\n").encode(),
                )
            finally:
                os.close(fd)
        finally:
            _busy = False


sys.addaudithook(audit)
fd = os.open("/output/audit.jsonl", os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o666)
try:
    os.write(fd, b'{"event":"hook_loaded","program":null,"location":null}\n')
finally:
    os.close(fd)
