"""Dựng adapter Claude từ cấu hình worker."""

import logging
import os
import subprocess
from collections.abc import Callable, Mapping
from functools import partial
from pathlib import Path
from typing import Any, NoReturn

from sqlalchemy import Engine, select

from aegisflow.contracts.entities import ErrorKind
from aegisflow.db.tables import runtime_profile
from aegisflow.execution.adapter import StageAdapter, StageInput, StageResult
from aegisflow.runtime.binding import BindingError
from aegisflow.runtime.cli_adapter import CliAdapter
from aegisflow.runtime.docker import Docker
from aegisflow.runtime.driver import driver_for
from aegisflow.runtime.profiles import BinaryIdentity, ProfileRejected, cli_version, inspect_binary
from aegisflow.runtime.sandbox import ensure_image
from aegisflow.runtime.skills import skills_volume
from aegisflow.settings import Settings

log = logging.getLogger("aegisflow.execution")

PROFILE_ID = "claude-linux"
CERTIFIED = frozenset({("claude", "read"), ("claude", "edit"), ("codex", "read"), ("codex", "edit")})


class _AuthAdapter:
    def run(self, stage_input: StageInput, output_dir: Path, stop: Callable[[], bool]) -> StageResult:
        return StageResult(error_kind=ErrorKind.AUTH, model_called=False)


def certified_binary(
    engine: Engine, path: Path | None, profile_id: str = PROFILE_ID, cli: str = "claude"
) -> Callable[[], BinaryIdentity]:
    def version(file: str) -> str:
        completed = subprocess.run(
            [file, "--version"], capture_output=True, timeout=10, env={"PATH": os.defpath}, check=True
        )
        return cli_version(completed.stdout.decode("utf-8"))

    def inspect() -> BinaryIdentity:
        """File chưa chứng nhận không được chạy, kể cả để hỏi phiên bản."""
        with engine.connect() as conn:
            expected = conn.scalar(
                select(runtime_profile.c.binary_sha256).where(
                    runtime_profile.c.id == profile_id, runtime_profile.c.certified_at.is_not(None)
                )
            )
        if path is None or expected is None:
            raise ProfileRejected("not_certified")
        binary_path = path
        if cli == "codex" and binary_path is not None:
            from aegisflow.runtime.codex_driver import find_codex_binary

            binary_path = find_codex_binary(binary_path)
        return inspect_binary(binary_path, version, expected_sha256=expected)

    return inspect


_binary = certified_binary


def _unknown_command(command_id: str) -> NoReturn:
    raise BindingError("command_unknown")


class _Checked:
    """Chỉ lỗi của file CLI thành AUTH; lỗi sau khi đã gọi model phải giữ nguyên để tính tiền đúng."""

    def __init__(self, binary: Callable[[], BinaryIdentity], build: Callable[..., StageAdapter]):
        self.binary, self.build = binary, build

    def run(self, stage_input: StageInput, output_dir: Path, stop: Callable[[], bool]) -> StageResult:
        try:
            identity = self.binary()
        except (OSError, ValueError, IndexError, subprocess.SubprocessError) as error:
            log.warning("cli_binary %s", getattr(error, "code", type(error).__name__))
            return StageResult(error_kind=ErrorKind.AUTH, model_called=False)
        return self.build(binary=lambda: identity).run(stage_input, output_dir, stop)


def claude_builder(
    engine: Engine, settings: Settings, docker: Docker | None, **overrides: Any
) -> Callable[..., StageAdapter]:
    """Trả hàm `build` cho RoutedAdapter; `overrides` thắng mọi giá trị khác (test)."""
    return cli_builder("claude", engine, settings, docker, **overrides)


def cli_builder(
    cli: str, engine: Engine, settings: Settings, docker: Docker | None, **overrides: Any
) -> Callable[..., StageAdapter]:
    if cli not in {"claude", "codex"}:
        raise ValueError("unknown_cli")
    if docker is None:
        return lambda **_: _AuthAdapter()
    path = settings.codex_path if cli == "codex" else settings.claude_path
    profile_id = f"{cli}-linux"
    binary = overrides.pop("binary", None) or certified_binary(engine, path, profile_id, cli)

    def build(*, skills: Mapping[str, tuple[Path, str]], **keywords: Any) -> StageAdapter:
        options: dict[str, Any] = {
            "engine": engine,
            "docker": docker,
            "settings": settings,
            "profile_id": profile_id,
            "commands": None,
            "rebind": _unknown_command,
            "skills": (lambda _, grant: skills_volume(docker, grant, skills, image=ensure_image(docker)))
            if skills
            else None,
            **keywords,
            **overrides,
        }
        if options.get("account_id") is None:
            return _AuthAdapter()
        return _Checked(binary, partial(CliAdapter, driver=driver_for(cli), **options))

    return build


def builders(
    engine: Engine, settings: Settings, docker: Docker | None
) -> Mapping[str, Callable[..., StageAdapter]]:
    result: dict[str, Callable[..., StageAdapter]] = {"claude": claude_builder(engine, settings, docker)}
    if settings.codex_path is not None:
        result["codex"] = cli_builder("codex", engine, settings, docker)
    return result
