"""Đọc cấu hình UI do chủ sở hữu giữ."""

import hashlib
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, ValidationError, field_validator, model_validator

from aegisflow.contracts.base import Contract, FrozenMap, Id, canonical_json
from aegisflow.design.errors import DesignRejected
from aegisflow.orchestration.registry import RegistryError, read_yaml


class NetworkRule(Contract):
    method: Id
    path: Id
    response_json: Any = Field(default=None, alias="json")
    status: int | None = Field(default=None, strict=True, ge=200, le=599)
    abort: bool | None = None
    hang: bool | None = None

    @model_validator(mode="after")
    def validate_response(self) -> Self:
        response = bool({"json", "response_json"} & self.model_fields_set)
        if response:
            valid = self.status is not None and self.abort is None and self.hang is None
        else:
            valid = (
                self.status is None
                and (self.abort is not None) != (self.hang is not None)
                and self.abort is not False
                and self.hang is not False
            )
        if not valid:
            raise ValueError("invalid_network_rule")
        return self


class UiTarget(Contract):
    role: Id | None = None
    name: Id | None = None
    label: Id | None = None
    test_id: Id | None = None

    @model_validator(mode="after")
    def validate_target(self) -> Self:
        role_name = self.role is not None and self.name is not None
        if sum((role_name, self.label is not None, self.test_id is not None)) != 1:
            raise ValueError("invalid_ui_target")
        if (self.role is None) != (self.name is None):
            raise ValueError("invalid_ui_target")
        return self


class UiState(Contract):
    ready: UiTarget
    query: FrozenMap[str, str] = Field(default_factory=dict)
    env: FrozenMap[str, str] = Field(default_factory=dict)
    network: tuple[NetworkRule, ...] = ()


class UiStep(Contract):
    type: Literal[
        "goto",
        "click",
        "fill",
        "press",
        "expect_text",
        "expect_visible",
        "expect_hidden",
        "expect_path",
    ]
    target: UiTarget | None = None
    path: str | None = None
    value: str | None = None

    @model_validator(mode="after")
    def validate_step(self) -> Self:
        expected: dict[str, frozenset[str]] = {
            "goto": frozenset({"path"}),
            "expect_path": frozenset({"path"}),
            "click": frozenset({"target"}),
            "expect_visible": frozenset({"target"}),
            "expect_hidden": frozenset({"target"}),
            "fill": frozenset({"target", "value"}),
            "press": frozenset({"target", "value"}),
            "expect_text": frozenset({"target", "value"}),
        }
        fields = frozenset(name for name in ("target", "path", "value") if getattr(self, name) is not None)
        if fields != expected[self.type]:
            raise ValueError("invalid_ui_step")
        if self.path is not None and (not self.path.startswith("/") or self.path.startswith("//")):
            raise ValueError("invalid_ui_step")
        return self


class UiBehaviour(Contract):
    route: str
    state: Id
    steps: tuple[UiStep, ...] = Field(min_length=1)


class Viewport(Contract):
    width: int = Field(strict=True, gt=0, le=10000)
    height: int = Field(strict=True, gt=0, le=10000)


class AxeException(Contract):
    rule: Id
    reason: str = Field(min_length=1)


class UiConfig(Contract):
    build: tuple[str, ...] = Field(min_length=1)
    start: tuple[str, ...] = Field(min_length=1)
    port: int = Field(strict=True, gt=0, le=65535)
    ready_path: str
    locale: Id
    theme: Literal["light", "dark"]
    timezone: Id
    now: datetime
    viewports: tuple[Viewport, ...] = (
        Viewport(width=1440, height=900),
        Viewport(width=1024, height=768),
    )
    threshold_ppm: int = Field(strict=True, ge=0, le=1_000_000, default=10_000)
    preview_files: tuple[str, ...] = ()
    axe_exceptions: tuple[AxeException, ...] = ()
    states: FrozenMap[Id, UiState]
    behaviours: FrozenMap[Id, UiBehaviour] = Field(default_factory=dict)

    @field_validator("build", "start")
    @classmethod
    def validate_argv(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(not item or "\0" in item for item in value):
            raise ValueError("invalid_command")
        return value

    @field_validator("preview_files")
    @classmethod
    def validate_preview_files(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(value)) != len(value):
            raise ValueError("invalid_preview_files")
        for path in value:
            parts = path.removesuffix("/").split("/")
            if any(part in ("", ".", "..") for part in parts) or any(char in path for char in "\\*?[]\0"):
                raise ValueError("invalid_preview_files")
        return value

    @field_validator("viewports")
    @classmethod
    def validate_viewports(cls, value: tuple[Viewport, ...]) -> tuple[Viewport, ...]:
        if not value or len({(item.width, item.height) for item in value}) != len(value):
            raise ValueError("invalid_viewports")
        return value

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError:
            raise ValueError("unknown_timezone") from None
        return value

    @field_validator("ready_path")
    @classmethod
    def validate_ready_path(cls, value: str) -> str:
        if not value.startswith("/") or value.startswith("//"):
            raise ValueError("invalid_ready_path")
        return value

    @field_validator("now")
    @classmethod
    def validate_now(cls, value: datetime) -> datetime:
        if value.utcoffset() is None:
            raise ValueError("now_requires_offset")
        return value

    @model_validator(mode="after")
    def validate_ui_references(self) -> Self:
        if len({name.casefold() for name in self.states}) != len(self.states):
            raise ValueError("duplicate_state_case")
        if len({name.casefold() for name in self.behaviours}) != len(self.behaviours):
            raise ValueError("duplicate_behaviour_case")
        for behaviour in self.behaviours.values():
            if not behaviour.route.startswith("/") or behaviour.route.startswith("//"):
                raise ValueError("invalid_behaviour_route")
            if behaviour.state not in self.states:
                raise ValueError("unknown_behaviour_state")
            for step in behaviour.steps:
                if step.path is not None and (not step.path.startswith("/") or step.path.startswith("//")):
                    raise ValueError("invalid_behaviour_path")
        for state in self.states.values():
            for rule in state.network:
                if not rule.path.startswith("/"):
                    raise ValueError("invalid_network_path")
        return self

    @property
    def digest(self) -> str:
        content = canonical_json(self.model_dump(mode="json"))
        return hashlib.sha256(content).hexdigest()


_PLAIN_REPO_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*\Z")


def load_ui(root: Path, repo_id: str) -> UiConfig | None:
    if _PLAIN_REPO_ID.fullmatch(repo_id) is None:
        raise DesignRejected("ui_config_invalid")
    ui_dir = root / "config" / "ui"
    path = ui_dir / f"{repo_id}.yaml"
    try:
        if ui_dir.is_symlink() or path.is_symlink():
            raise ValueError("symlink")
        raw = read_yaml(root, f"config/ui/{repo_id}.yaml")
        return UiConfig.model_validate(raw)
    except RegistryError as error:
        if error.code == "missing_file":
            return None
        raise DesignRejected("ui_config_invalid") from None
    except (OSError, TypeError, ValueError, ValidationError):
        raise DesignRejected("ui_config_invalid") from None
