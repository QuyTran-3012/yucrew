"""Khóa bất biến cho từng ô kiểm giao diện."""

import hashlib
from urllib.parse import quote, unquote

from aegisflow.contracts.base import Contract, Id, canonical_json
from aegisflow.design.ui_config import UiState, Viewport


class KeyParts(Contract):
    route: Id
    state: Id
    viewport: Id
    locale: Id
    theme: Id
    fixture_version: Id


def _viewport(value: Viewport | tuple[int, int] | str) -> str:
    if isinstance(value, Viewport):
        return f"{value.width}x{value.height}"
    if isinstance(value, tuple):
        if len(value) != 2:
            raise ValueError("invalid_viewport")
        return f"{value[0]}x{value[1]}"
    return value


def comparison_key(
    route: str,
    state: str,
    viewport: Viewport | tuple[int, int] | str,
    locale: str,
    theme: str,
    fixture_version: str,
) -> str:
    parts = (route, state, _viewport(viewport), locale, theme, fixture_version)
    result = "|".join(quote(part, safe="") for part in parts)
    KeyParts(
        route=route,
        state=state,
        viewport=_viewport(viewport),
        locale=locale,
        theme=theme,
        fixture_version=fixture_version,
    )
    return result


def parse_key(text: str) -> KeyParts:
    parts = text.split("|")
    if len(parts) != 6:
        raise ValueError("invalid_comparison_key")
    try:
        return KeyParts(
            route=unquote(parts[0]),
            state=unquote(parts[1]),
            viewport=unquote(parts[2]),
            locale=unquote(parts[3]),
            theme=unquote(parts[4]),
            fixture_version=unquote(parts[5]),
        )
    except ValueError:
        raise ValueError("invalid_comparison_key") from None


def fixture_version(state_config: UiState) -> str:
    content = state_config.model_dump(mode="json", include={"query", "env", "network"})
    return hashlib.sha256(canonical_json(content)).hexdigest()
