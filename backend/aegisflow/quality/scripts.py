"""Lệnh kiểm từ cấu hình tin cậy, không lấy lệnh từ repo đích."""

import re
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import Field, ValidationError, field_validator, model_validator

from aegisflow.contracts.base import Contract, FrozenMap, Id
from aegisflow.orchestration.registry import RegistryError, read_yaml
from aegisflow.quality.errors import ReportRejected


class Need(Contract):
    module: str | None = None
    path: str | None = None

    @model_validator(mode="after")
    def validate_need(self) -> Self:
        if (self.module is None) == (self.path is None):
            raise ValueError("invalid_need")
        if self.module is not None and not re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", self.module):
            raise ValueError("invalid_need")
        if self.path is not None and (
            not self.path
            or self.path.startswith("/")
            or "\\" in self.path
            or any(p in ("", ".", "..") for p in self.path.split("/"))
            or any(ord(c) < 32 for c in self.path)
        ):
            raise ValueError("invalid_need")
        return self


class CheckScript(Contract):
    id: Id
    argv: tuple[Annotated[str, Field(strict=True, min_length=1)], ...] = Field(min_length=1)
    timeout_s: Annotated[float, Field(strict=True, gt=0, le=600)]
    needs: tuple[Need, ...]
    suite: Id

    @field_validator("argv")
    @classmethod
    def validate_argv(cls, argv: tuple[str, ...]) -> tuple[str, ...]:
        if not any("{report}" in arg for arg in argv):
            raise ValueError("report_required")
        if any(
            "\0" in arg or "{" in arg.replace("{report}", "") or "}" in arg.replace("{report}", "")
            for arg in argv
        ):
            raise ValueError("invalid_argument")
        return argv


class CommandCheck(Contract):
    id: Literal["typecheck", "lint", "build"]
    argv: tuple[Annotated[str, Field(strict=True, min_length=1)], ...] = Field(min_length=1)
    next_argv: tuple[Annotated[str, Field(strict=True, min_length=1)], ...] | None = None
    timeout_s: Annotated[float, Field(strict=True, gt=0, le=600)]
    needs: tuple[Need, ...]

    @model_validator(mode="after")
    def validate_command(self) -> Self:
        if any(any(c in arg for c in "\0{}") for arg in (*self.argv, *(self.next_argv or ()))):
            raise ValueError("invalid_argument")
        if self.next_argv is not None and (not self.next_argv or self.id != "typecheck"):
            raise ValueError("invalid_argument")
        return self


class Scripts(Contract):
    scripts: FrozenMap[Id, CheckScript | CommandCheck]


def _load(root: Path) -> tuple[CheckScript | CommandCheck, ...]:
    try:
        scripts = Scripts.model_validate(read_yaml(root, "config/scripts.yaml")).scripts
        if any(key != script.id for key, script in scripts.items()):
            raise ValueError("invalid_id")
        suites = [s.suite for s in scripts.values() if isinstance(s, CheckScript)]
        if len(set(suites)) != len(suites):
            raise ValueError("duplicate_suite")
        return tuple(scripts.values())
    except (RegistryError, ValidationError, ValueError):
        raise ReportRejected("scripts_invalid") from None


def load_scripts(root: Path) -> tuple[CheckScript, ...]:
    return tuple(script for script in _load(root) if isinstance(script, CheckScript))


def load_commands(root: Path) -> tuple[CommandCheck, ...]:
    return tuple(script for script in _load(root) if isinstance(script, CommandCheck))
