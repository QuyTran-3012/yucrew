from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import Field, JsonValue, field_validator, model_validator

from aegisflow.contracts.base import Contract, Counter, Id, Revision, Sha256

ExitCode = Annotated[int, Field(strict=True)]
ProfileName = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")]


class NetworkEndpoint(Contract):
    host: Id
    port: Annotated[int, Field(strict=True, ge=1, le=65535)]


class CapabilityManifest(Contract):
    attempt_id: Id
    generation: Counter
    policy_epoch: Counter
    cli: Id
    cli_version: Id
    os: Id
    tools: tuple[Id, ...]
    network_allowlist: tuple[NetworkEndpoint, ...]
    config_digest: Sha256
    image_digest: Sha256

    @field_validator("tools")
    @classmethod
    def ordered_tools(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if tuple(sorted(set(value))) != value:
            raise ValueError("tools must be sorted and unique")
        return value


class CommandBinding(Contract):
    argv: Annotated[tuple[str, ...], Field(min_length=1)]
    executable_digest: Sha256
    cwd: str
    env_profile: ProfileName
    image_digest: Sha256
    policy_epoch: Counter

    @field_validator("argv")
    @classmethod
    def valid_argv(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any("\x00" in arg for arg in value):
            raise ValueError("argv must not contain NUL")
        return value

    @field_validator("cwd")
    @classmethod
    def valid_cwd(cls, value: str) -> str:
        if not value.startswith("/") or value.startswith("//") or ".." in value.split("/") or "\x00" in value:
            raise ValueError("cwd must be an absolute sandbox path without parent traversal")
        return value


def binding_matches(approved: CommandBinding, actual: CommandBinding) -> list[str]:
    return [name for name in CommandBinding.model_fields if getattr(approved, name) != getattr(actual, name)]


class ProcessReceipt(Contract):
    attempt_id: Id
    generation: Counter
    policy_epoch: Counter
    exit_code: ExitCode | None
    extinction: Literal["confirmed", "survivors", "unknown"]

    @property
    def is_clean(self) -> bool:
        return self.exit_code == 0 and self.extinction == "confirmed"

    @property
    def needs_reconciliation(self) -> bool:
        return self.extinction != "confirmed"


class ToolResult(Contract):
    exit_code: ExitCode | None = None
    executed: Counter | None = None
    passed: Counter | None = None
    failed: Counter | None = None
    skipped: Counter | None = None
    error_code: Id | None = None


class ToolReceipt(ToolResult):
    attempt_id: Id
    generation: Counter
    policy_epoch: Counter
    kind: Literal["file_read", "file_write", "command", "test"]
    raw_ref: Id | None
    projection_ref: Id
    projection: ToolResult

    @model_validator(mode="after")
    def validate_projection(self) -> Self:
        if self.raw_ref is not None and self.raw_ref == self.projection_ref:
            raise ValueError("raw and projection references must be distinct")
        if self.kind in ("command", "test") and self.exit_code is None and self.error_code is None:
            raise ValueError("process tools require exit_code")
        if self.exit_code is not None and self.exit_code != 0 and self.raw_ref is None:
            raise ValueError("failed tool requires raw output")
        if self.kind == "test":
            if any(v is None for v in (self.executed, self.passed, self.failed, self.skipped)):
                raise ValueError("test counts are required")
            assert self.executed is not None and self.passed is not None and self.failed is not None
            # Skipped tests are not executed.
            if self.executed != self.passed + self.failed:
                raise ValueError("executed must equal passed plus failed")
        for name in ToolResult.model_fields:
            if getattr(self, name) != getattr(self.projection, name):
                raise ValueError("projection must preserve result fields")
        return self


class ControllerEvent(Contract):
    attempt_id: Id
    generation: Counter
    policy_epoch: Counter
    controller_instance_id: Id
    run_id: Id
    seq: Revision
    at: datetime
    type: Id
    payload: dict[str, JsonValue]


class StreamEvent(Contract):
    attempt_id: Id | None = None
    generation: Counter | None = None
    policy_epoch: Counter | None = None
    project_id: Id
    stream_seq: Revision
    schema_version: Id
    type: Id
    payload: dict[str, JsonValue]

    @model_validator(mode="after")
    def validate_attempt(self) -> Self:
        if (self.attempt_id is None) != (self.generation is None):
            raise ValueError("attempt_id and generation must be present together")
        return self

    @field_validator("payload")
    @classmethod
    def metadata_only(cls, value: dict[str, JsonValue]) -> dict[str, JsonValue]:
        forbidden = {"prompt", "output", "content", "stderr", "stdout", "token", "secret", "password"}

        def check(item: JsonValue) -> None:
            if isinstance(item, dict):
                for key, child in item.items():
                    if key.casefold() in forbidden:
                        raise ValueError("payload contains a prohibited key")
                    check(child)
            elif isinstance(item, list):
                for child in item:
                    check(child)

        check(value)
        return value
