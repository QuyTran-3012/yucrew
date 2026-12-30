"""Đích tạo project và dấu xác nhận của chủ sở hữu."""

import hashlib
import re
from typing import Literal

from pydantic import field_validator

from aegisflow.bootstrap.contracts import Template
from aegisflow.contracts.base import Contract, canonical_json

OperationKind = Literal["create_repository", "create_seed"]
OPERATIONS: tuple[OperationKind, ...] = ("create_repository", "create_seed")


class Target(Contract):
    owner: str
    name: str
    visibility: Literal["private", "public"]
    branch: str

    @field_validator("owner", "name")
    @classmethod
    def safe_name(cls, value: str, info) -> str:
        pattern = (
            r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?"
            if info.field_name == "owner"
            else r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}"
        )
        if not re.fullmatch(pattern, value) or ".." in value or value.lower().endswith(".git"):
            raise ValueError("invalid_target")
        if info.field_name == "owner" and "--" in value:
            raise ValueError("invalid_target")
        return value

    @field_validator("branch")
    @classmethod
    def safe_branch(cls, value: str) -> str:
        parts = value.split("/")
        if (
            not value
            or len(value.encode("utf-8", errors="replace")) > 255
            or value in {"@", "HEAD"}
            or value.startswith("-")
            or value.endswith(".")
            or ".." in value
            or "@{" in value
            or any(not part or part.startswith(".") or part.endswith(".lock") for part in parts)
            or any(ord(char) < 33 or ord(char) == 127 or char in "~^:?*[\\" for char in value)
            or any(0xD800 <= ord(char) <= 0xDFFF for char in value)
        ):
            raise ValueError("invalid_branch")
        return value


def seed(target: Target, template: Template | None) -> tuple[str, str]:
    """Seed tối thiểu chỉ chứa tên project đã kiểm tra."""
    return "README.md", f"# {target.name}\n"


def consent_digest(
    preview_digest: str, target: Target, seed_digest: str, allowed_operations: tuple[OperationKind, ...]
) -> str:
    return hashlib.sha256(
        canonical_json(
            {
                "preview": preview_digest,
                "target": target.model_dump(mode="json"),
                "seed": seed_digest,
                "operations": sorted(set(allowed_operations)),
            }
        )
    ).hexdigest()
