"""Cấu hình bộ quét đã ghim."""

import hashlib
from pathlib import Path

import yaml
from pydantic import Field, ValidationError

from aegisflow.contracts.base import Contract, Sha256
from aegisflow.quality.errors import ReportRejected


class ScannerConfig(Contract):
    version: str = Field(min_length=1)
    ruleset: str
    sha256: Sha256
    timeout: float = Field(gt=0, le=3600)


class ChecksConfig(Contract):
    gitleaks: ScannerConfig
    semgrep: ScannerConfig


def load_checks(root: Path) -> ChecksConfig:
    try:
        config = ChecksConfig.model_validate(yaml.safe_load((root / "config/checks.yaml").read_bytes()))
        scan_dir = (root / "config/scan").resolve()
        empty = scan_dir / "empty"
        if empty.is_symlink() or empty.read_bytes() != b"":
            raise ValueError
        for scanner in (config.gitleaks, config.semgrep):
            path = (root / scanner.ruleset).resolve()
            if not path.is_relative_to(scan_dir) or not path.is_file():
                raise ValueError
            if hashlib.sha256(path.read_bytes()).hexdigest() != scanner.sha256:
                raise ValueError
        return config
    except (OSError, ValueError, ValidationError, yaml.YAMLError):
        raise ReportRejected("ruleset_invalid") from None
