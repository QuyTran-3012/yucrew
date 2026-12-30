from dataclasses import dataclass


@dataclass(frozen=True)
class ToolOutput:
    exit_code: int | None
    stdout: str
    stderr: str
    timed_out: bool
    truncated: bool
