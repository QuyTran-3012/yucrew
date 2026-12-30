import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Annotated, Any, TypeVar

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, PlainSerializer, field_validator


def _validate_id(value: str) -> str:
    if value != value.strip():
        raise ValueError("identifier must not have surrounding whitespace")
    return value


Counter = Annotated[int, Field(strict=True, ge=0)]
Revision = Annotated[int, Field(strict=True, ge=1)]
Flag = Annotated[bool, Field(strict=True)]
Id = Annotated[str, Field(min_length=1), AfterValidator(_validate_id)]
Text = Annotated[str, Field(strict=True, min_length=1, pattern=r"\S")]


def _plain_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _plain_value(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return tuple(_plain_value(item) for item in value)
    return value


K = TypeVar("K")
V = TypeVar("V")
FrozenMap = Annotated[
    Mapping[K, V],
    AfterValidator(lambda value: MappingProxyType(dict(value))),
    PlainSerializer(_plain_value, return_type=dict),
]

Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
GitSha = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
RequestKey = Annotated[str, Field(pattern=r"^REQ-[0-9]+$")]
TaskKey = Annotated[str, Field(pattern=r"^TASK-[0-9]+$")]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    @field_validator("*", mode="after")
    @classmethod
    def normalize_datetime(cls, value: Any) -> Any:
        if isinstance(value, datetime):
            if value.utcoffset() is None:
                raise ValueError("datetime must be timezone-aware")
            return value.astimezone(UTC)
        if isinstance(value, tuple):
            return tuple(cls.normalize_datetime(item) for item in value)
        if isinstance(value, list):
            return [cls.normalize_datetime(item) for item in value]
        if isinstance(value, dict):
            return {key: cls.normalize_datetime(item) for key, item in value.items()}
        return value


def canonical_json(value: Any) -> bytes:
    def validate(item: Any) -> None:
        if isinstance(item, dict):
            if any(not isinstance(key, str) for key in item):
                raise ValueError("JSON object keys must be strings")
            for child in item.values():
                validate(child)
        elif isinstance(item, list):
            for child in item:
                validate(child)
        elif item is not None and not isinstance(item, (str, int, float, bool)):
            raise TypeError("expected a JSON value")

    validate(value)
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def digest_of(model: Contract, exclude: set[str] | frozenset[str] = frozenset()) -> str:
    unknown = exclude - type(model).model_fields.keys()
    if unknown:
        raise ValueError(f"unknown fields: {sorted(unknown)}")
    return hashlib.sha256(canonical_json(model.model_dump(mode="json", exclude=set(exclude)))).hexdigest()
