"""Cấu hình đọc từ biến môi trường YUCREW_*."""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal, Self

from pydantic import Field, field_validator, model_validator

from aegisflow.contracts.base import Contract
from aegisflow.usage.policy import BudgetPolicy

if TYPE_CHECKING:
    from aegisflow.design.browser_image import BrowserTools


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


_BUILTIN_SKILLS = Path(__file__).resolve().parents[2] / "skills/builtin"

# Đúng https://host[:port]: không userinfo, đường dẫn, query hay fragment.
_ORIGIN = re.compile(r"https://(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9.-]+)(:[0-9]{1,5})?")


def _is_origin(value: str) -> bool:
    """Chỉ nhận đúng chuỗi trình duyệt gửi trong header Origin, vì server so bằng từng ký tự."""
    matched = _ORIGIN.fullmatch(value)
    if not matched:
        return False
    host, port = matched[1], matched[2]
    if host != host.lower():
        return False
    # Cổng mặc định 443 và số 0 đứng đầu bị trình duyệt bỏ đi.
    if port and not (0 < int(port[1:]) <= 65535 and port[1:] == str(int(port[1:])) != "443"):
        return False
    try:
        if host.startswith("["):
            return str(ipaddress.IPv6Address(host[1:-1])) == host[1:-1]
        # Nhãn cuối là số thì trình duyệt đọc cả host như IPv4 và viết lại dạng bốn số.
        if re.fullmatch(r"[0-9]+|0x[0-9a-f]*", host.removesuffix(".").rsplit(".", 1)[-1]):
            return str(ipaddress.IPv4Address(host)) == host
    except ValueError:
        return False
    return True


class Settings(Contract):
    database_url: str = Field(repr=False)
    data_dir: Path
    console_origin: str = "https://console.yucrew.localhost:8443"
    bind_host: str = "127.0.0.1"
    bind_port: Annotated[int, Field(ge=1, le=65535)] = 8100
    key_file: Path | None = None
    library_tools: Path | None = None
    graph_image: str | None = None
    diagram_image: str | None = None
    impact_check: bool = True
    claude_path: Path | None = None
    gitleaks_path: Path | None = None
    semgrep_venv: Path | None = None
    browser_chrome: Path | None = None
    browser_node: Path | None = None
    browser_playwright: Path | None = None
    browser_axe: Path | None = None
    browser_fonts: str | None = None
    execution: Literal["simulated", "claude"] = "simulated"
    github: Literal["simulated", "real"] = "simulated"
    merge: Literal["off", "on"] = "off"
    bootstrap: Literal["off", "on"] = "off"
    language: Literal["vi", "en"] | None = None
    previews: Literal["off", "on"] = "on"
    dependencies: Literal["off", "on"] = "off"
    knowledge: Literal["off", "on"] = "off"
    code_map_prompt: Literal["off", "on"] = "off"
    code_map_prompt_tokens: Annotated[int, Field(ge=1, le=1500)] = 1500
    library: Literal["off", "bundled"] = "off"
    library_content_import: Literal["off", "on"] = Field(
        default="off", description="Khả năng nhập nội dung Library của bản cài, do người vận hành xác nhận."
    )
    preview_install_id: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,99}$")
    claude_account: str | None = None
    claude_model_cheap: str = "claude-haiku-5-5"
    claude_model_strong: str = "claude-sonnet-5-6"
    codex_path: Path | None = None
    codex_account: str | None = None
    codex_model_cheap: str | None = None
    codex_model_strong: str | None = None
    skill_roots: str | None = None
    timezone: str = BudgetPolicy().timezone
    project_day_tokens: Annotated[int, Field(gt=0)] = BudgetPolicy().project_day_tokens
    global_day_tokens: Annotated[int, Field(gt=0)] = BudgetPolicy().global_day_tokens

    @model_validator(mode="after")
    def valid_execution(self) -> Self:
        if any(not value.strip() for value in (self.claude_model_cheap, self.claude_model_strong)):
            raise ValueError("claude_model_invalid")
        if self.merge == "on" and self.github != "real":
            raise ValueError("merge_requires_real_github")
        self.parsed_skill_roots()
        self.browser_tools()
        return self

    def browser_tools(self) -> BrowserTools | None:
        from aegisflow.design.browser_image import BrowserTools

        paths = (self.browser_chrome, self.browser_node, self.browser_playwright, self.browser_axe)
        if all(value is None for value in (*paths, self.browser_fonts)):
            return None
        if any(value is None for value in (*paths, self.browser_fonts)):
            raise ValueError("browser_tools_incomplete")
        assert self.browser_fonts is not None
        fonts = tuple(Path(value) for value in self.browser_fonts.split(":"))
        if any(not path.is_absolute() for path in (*paths, *fonts) if path is not None):
            raise ValueError("browser_path_not_absolute")
        assert all(path is not None for path in paths)
        assert self.browser_chrome and self.browser_node and self.browser_playwright and self.browser_axe
        return BrowserTools(
            self.browser_chrome, self.browser_node, self.browser_playwright, self.browser_axe, fonts
        )

    def default_model_for(self, cli: str, tier: str) -> str | None:
        if cli not in ("claude", "codex") or tier not in ("cheap", "strong"):
            raise ValueError("cli_not_configured")
        return getattr(self, f"{cli}_model_{tier}")

    def model_for(self, cli: str, tier: str) -> str:
        if cli == "claude":
            return self.claude_model_strong if tier == "strong" else self.claude_model_cheap
        if cli == "codex" and self.codex_path is not None:
            model = self.codex_model_strong if tier == "strong" else self.codex_model_cheap
            if model:
                return model
        raise ValueError("cli_not_configured")

    def parsed_skill_roots(self) -> dict[str, Path]:
        result: dict[str, Path] = {}
        for entry in self.skill_roots.split(":") if self.skill_roots else ():
            name, separator, path = entry.partition("=")
            if (
                not separator
                or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", name)
                or name in result
                or not Path(path).is_absolute()
            ):
                raise ValueError("skill_roots_invalid")
            result[name] = Path(path)
        # Skill đi kèm sản phẩm luôn có sẵn; khai cùng tên trong biến môi trường thì bản khai thắng.
        result.setdefault("builtin", _BUILTIN_SKILLS)
        return result

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value: str) -> str:
        return BudgetPolicy(timezone=value).timezone

    def budget_policy(self) -> BudgetPolicy:
        return BudgetPolicy(
            timezone=self.timezone,
            project_day_tokens=self.project_day_tokens,
            global_day_tokens=self.global_day_tokens,
        )

    @field_validator("console_origin")
    @classmethod
    def https_origin(cls, value: str) -> str:
        if not _is_origin(value):
            raise ValueError("console_origin_invalid")
        return value

    @field_validator(
        "key_file",
        "library_tools",
        "diagram_image",
        "claude_path",
        "gitleaks_path",
        "semgrep_venv",
        "browser_chrome",
        "browser_node",
        "browser_playwright",
        "browser_axe",
        "browser_fonts",
        "claude_account",
        "codex_path",
        "codex_account",
        "codex_model_cheap",
        "codex_model_strong",
        "skill_roots",
        mode="before",
    )
    @classmethod
    def empty_is_none(cls, value: object) -> object:
        return None if value == "" else value

    @field_validator("diagram_image")
    @classmethod
    def diagram_unavailable(cls, value: str | None) -> str | None:
        return None if value == "unavailable" else value

    @field_validator("gitleaks_path", "semgrep_venv", "library_tools")
    @classmethod
    def scanner_absolute(cls, value: Path | None) -> Path | None:
        if value is not None and not value.is_absolute():
            raise ValueError("scanner_path_not_absolute")
        return value

    @field_validator("bind_host")
    @classmethod
    def loopback_only(cls, value: str) -> str:
        if not is_loopback(value):
            raise ValueError("bind_host_not_loopback")
        return value

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> Self:
        values = {
            name: environ[variable]
            for name in cls.model_fields
            if (variable := f"YUCREW_{name.upper()}") in environ
        }
        for required in ("database_url", "data_dir"):
            if not values.get(required):
                raise ValueError(f"{required}_required")
        return cls.model_validate(values)
