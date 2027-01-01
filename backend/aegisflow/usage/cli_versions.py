"""Strict loader for supported CLI usage formats."""

import json
import re
from datetime import date
from pathlib import Path
from typing import TypedDict

FORMATS = {
    "claude-result-v1": (
        "claude",
        "result",
        "final",
        "cache_read_input_tokens",
        "cache_creation_input_tokens",
    ),
    "codex-turn-v1": ("openai", "turn.completed", "delta", "cached_input_tokens", None),
}
_FIELDS = {"cli", "version", "format", "date", "note"}
_DEFAULT_PATH = Path(__file__).with_name("cli_versions.json")


class CliVersion(TypedDict):
    cli: str
    version: str
    format: str
    date: str
    note: str


def load_versions(path: Path = _DEFAULT_PATH) -> dict[str, tuple[str, str, str, str, str | None]]:
    try:
        content = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError("cli_version_registry_invalid") from error
    if not isinstance(content, list):
        raise ValueError("cli_version_registry_invalid")
    result = {}
    for entry in content:
        if not isinstance(entry, dict) or set(entry) != _FIELDS:
            raise ValueError("cli_version_registry_invalid")
        cli, version, format_name, release_date, note = (
            entry[key] for key in ("cli", "version", "format", "date", "note")
        )
        if (
            cli not in ("claude", "codex")
            or not isinstance(version, str)
            or not re.fullmatch(r"\d+\.\d+\.\d+", version)
            or not isinstance(format_name, str)
            or format_name not in FORMATS
            or FORMATS[format_name][0] != ("claude" if cli == "claude" else "openai")
            or not isinstance(release_date, str)
            or not isinstance(note, str)
            or not note.strip()
        ):
            raise ValueError("cli_version_registry_invalid")
        try:
            date.fromisoformat(release_date)
        except ValueError:
            raise ValueError("cli_version_registry_invalid") from None
        key = f"{cli}/{version}"
        if key in result:
            raise ValueError("cli_version_registry_invalid")
        result[key] = FORMATS[format_name]
    return result
