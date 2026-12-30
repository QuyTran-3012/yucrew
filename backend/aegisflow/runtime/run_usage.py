"""Đọc usage từ spool và phiên Claude."""

import hashlib
import os
import stat
from collections.abc import Iterator
from pathlib import Path

from aegisflow.contracts.usage import UsageRecord
from aegisflow.runtime.driver import CliDriver, driver_for
from aegisflow.runtime.spool import SpoolConflict, SpoolCorrupt, replay
from aegisflow.usage.normalize import normalize
from aegisflow.usage.parser import RunUsage


def _lines(directory: int) -> Iterator[str]:
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        fd = os.open(
                            entry.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory
                        )
                        try:
                            yield from _lines(fd)
                        finally:
                            os.close(fd)
                    elif entry.name.endswith(".jsonl") and entry.is_file(follow_symlinks=False):
                        fd = os.open(
                            entry.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory
                        )
                        with os.fdopen(fd, encoding="utf-8", errors="replace") as file:
                            if stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                                yield from file
                except OSError:
                    continue
    except OSError:
        return


def session_lines(home: Path) -> list[str]:
    lines: list[str] = []
    try:
        fd = os.open(home, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for part in ("config", "projects"):
                next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = next_fd
            lines.extend(_lines(fd))
        finally:
            os.close(fd)
    except OSError:
        pass
    return lines


def read_run_usage(run_dir: Path, *, adapter_version: str, driver: CliDriver | None = None) -> RunUsage:
    stdout = ""
    intact = False
    try:
        batch = replay(run_dir / "state/run.spool", 0)
        stdout = b"".join(frame.payload for frame in batch.frames if frame.kind == "stdout").decode("utf-8")
        intact = not batch.torn and bool(stdout)
    except (OSError, ValueError, UnicodeError, SpoolCorrupt, SpoolConflict):
        pass
    usage = (driver or driver_for("claude")).usage(adapter_version, stdout, run_dir / "home")
    key = hashlib.sha256(os.fsencode(run_dir.absolute())).hexdigest()
    samples = tuple(
        sample if sample.call_key else sample.model_copy(update={"call_key": f"{key}/{sample.raw_digest}"})
        for sample in usage.samples
    )
    return usage.model_copy(update={"complete": usage.complete and intact, "samples": samples})


def usage_records(usage: RunUsage) -> tuple[UsageRecord, ...]:
    # Phiên đã gộp theo message id: mỗi mẫu là tổng của một lần gọi, sổ quỹ chỉ nhận dạng này.
    return tuple(
        normalize(
            sample.model_copy(update={"mode": "final"}),
            # OpenAI tính token đọc từ cache trong input, Anthropic thì tách riêng.
            convention="cache_inside_input" if sample.provider == "openai" else "cache_outside_input",
        )
        for sample in usage.samples
    )
