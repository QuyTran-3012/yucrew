#!/usr/bin/env python3
"""Check an installed CLI against the offline fake-model conformance suite."""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("cli", choices=("claude", "codex"))
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    binary = args.path.resolve()
    try:
        result = subprocess.run(
            [str(binary), "--version"],
            capture_output=True,
            check=True,
            text=True,
            timeout=10,
            env={"PATH": os.environ.get("PATH", os.defpath), "HOME": "/nonexistent"},
        )
    except (OSError, subprocess.SubprocessError):
        print("cli_version_read_failed")
        return 1
    match = re.search(r"\b\d+\.\d+\.\d+\b", result.stdout)
    if match is None:
        print("cli_version_read_failed")
        return 1
    version = match.group()
    profile = "codex-linux" if args.cli == "codex" else "claude-linux"
    project = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix="yucrew-cli-check-") as directory:
        report_dir = Path(directory) / "report"
        checked = subprocess.run(
            [
                sys.executable,
                "-m",
                "aegisflow.runtime.conformance",
                "--cli",
                str(binary),
                "--profile",
                profile,
                "--out",
                str(report_dir),
                "--allow-unknown-version",
            ],
            cwd=project / "backend",
            env={
                **{
                    key: os.environ[key]
                    for key in ("PATH", "TMPDIR", "UV_CACHE_DIR", "DOCKER_HOST")
                    if key in os.environ
                },
                "HOME": str(Path(directory)),
                "YUCREW_CHECK_CLI_VERSION": version,
            },
            check=False,
        )
        try:
            report = json.loads(
                (report_dir / "report.json").read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            print("conformance_report_missing")
            return 1
    if checked.returncode or report.get("status") != "certified":
        failures = [
            case.get("id")
            for case in report.get("cases", [])
            if case.get("status") != "pass"
        ]
        print(
            "format_or_conformance_diff: " + ", ".join(str(field) for field in failures)
        )
        return 1
    entry = {
        "cli": args.cli,
        "version": version,
        "format": "claude-result-v1" if args.cli == "claude" else "codex-turn-v1",
        "date": "YYYY-MM-DD",
        "note": "Conformance passed against the fake model; record observed usage format.",
    }
    entries = json.loads(
        (project / "backend/aegisflow/usage/cli_versions.json").read_text(
            encoding="utf-8"
        )
    )
    if any(item["cli"] == args.cli and item["version"] == version for item in entries):
        print(f"already_registered: {args.cli}/{version}")
        return 0
    print(json.dumps(entry, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
