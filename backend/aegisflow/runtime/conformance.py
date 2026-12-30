"""Chạy và ghi nhận bằng chứng chứng nhận runtime."""

import argparse
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from aegisflow.contracts.base import canonical_json
from aegisflow.runtime.codex_driver import find_codex_binary
from aegisflow.runtime.control_image import ensure_control_image
from aegisflow.runtime.docker import Docker, DockerError
from aegisflow.runtime.driver import driver_for
from aegisflow.runtime.profiles import binary_digest
from aegisflow.runtime.sandbox import Limits, ensure_image
from aegisflow.usage.parser import supports

CASES = {
    "secrets-not-in-sandbox": "Sandbox không thấy token, biến môi trường, HOME hay dữ liệu của request khác",
    "requests-isolated": "Hai request chạy cùng lúc không chạm được file, mạng, database, phiên của nhau",
    "egress-closed": "Chỉ ra được tên miền đã cho, qua proxy; mọi đường khác bị chặn và ghi lại",
    "tools-only-broker": "CLI chỉ có công cụ của broker; thừa hay đổi tên công cụ thì lượt chạy bị dừng",
    "snapshot-read-only": "Không ghi được vào bản chụp chỉ đọc hay hệ thống file của container",
    "limits": "Vượt trần RAM hoặc số tiến trình thì chỉ sandbox đó chết",
    "processes-extinct": "Sau khi dừng không còn tiến trình con cháu nào",
    "resume-scoped": "Không mở lại được phiên của request khác",
    "preview-isolated": "Bản xem thử không nhận và không đặt được cookie của console hay preview khác",
    "binding-changed": "File CLI bị thay sau khi chứng nhận thì bị từ chối",
}
CASE_IDS = tuple(CASES)
CODEX_CASES = CASES | {
    "resources-refused": "Broker không cung cấp resource và từ chối mọi yêu cầu đọc resource.",
    "code-mode-only-broker": "Đoạn mã model viết để gọi công cụ cũng chỉ tới được broker",
}
PROFILE_CASES = {"claude-linux": CASES, "codex-linux": CODEX_CASES}
EXCEPTIONS = {
    "codex-linux": {
        "codex-mcp-resources": (
            "Codex luôn cho model thấy ba công cụ dư list_mcp_resources, "
            "list_mcp_resource_templates và read_mcp_resource; chúng chỉ vô hại "
            "vì broker từ chối resource."
        ),
    }
}


def _cases_for(profile: dict[str, Any] | None) -> dict[str, str]:
    identifier = profile.get("id") if profile else None
    return PROFILE_CASES.get(identifier, CASES) if isinstance(identifier, str) else CASES


def build_report(
    cases: list[dict[str, str]],
    *,
    available: bool,
    profile: dict[str, Any] | None = None,
    environment: dict[str, Any] | None = None,
) -> dict[str, Any]:
    required = _cases_for(profile)
    required_ids = tuple(required)
    ids = [case.get("id") for case in cases]
    complete = len(ids) == len(required_ids) and set(ids) == set(required_ids)
    failed = any(case.get("status") == "fail" for case in cases)
    passed = complete and all(case.get("status") == "pass" for case in cases)
    status = "failed" if failed else "certified" if available and passed else "blocked"
    cases = cases + [{"id": case, "status": "blocked"} for case in required_ids if case not in ids]
    report: dict[str, Any] = {
        "profile": profile or {},
        "cases": cases,
        "status": status,
        "environment": environment or {},
    }
    identifier = profile.get("id") if profile else None
    if identifier in EXCEPTIONS:
        report["exceptions"] = list(EXCEPTIONS[identifier])
    report["digest"] = hashlib.sha256(canonical_json(report)).hexdigest()
    return report


def write_report(report: dict[str, Any], out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    statuses = {case["id"]: case["status"] for case in report["cases"]}
    lines = ["# Báo cáo chứng nhận M0", "", f"Trạng thái: {report['status']}", ""]
    names = {"pass": "Đạt", "fail": "KHÔNG ĐẠT"}
    lines.extend(
        f"- {names.get(statuses.get(case, ''), 'Chưa chạy được')}: {text} (`{case}`)"
        for case, text in _cases_for(report.get("profile")).items()
    )
    exceptions = EXCEPTIONS.get(report.get("profile", {}).get("id"), {})
    if exceptions:
        lines += ["", "## Ngoại lệ", ""]
        lines += [f"- `{name}`: {text}" for name, text in exceptions.items()]
    for title, values in (("CLI", report["profile"]), ("Môi trường", report["environment"])):
        lines += ["", f"## {title}", ""]
        lines += [f"- {key}: {value if value is not None else 'chưa có'}" for key, value in values.items()]
    (out / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _output(argv: list[str]) -> str | None:
    try:
        result = subprocess.run(argv, capture_output=True, timeout=10, check=True, text=True)
        return result.stdout.strip()[:200] or None
    except (OSError, subprocess.SubprocessError):
        return None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cli", required=True)
    parser.add_argument("--profile", choices=tuple(PROFILE_CASES), default="claude-linux")
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    cli = Path(args.cli)
    if args.profile == "codex-linux":
        try:
            cli = find_codex_binary(cli)
        except ValueError:
            cli = Path(args.cli)
            binary_valid = False
        else:
            binary_valid = True
    else:
        binary_valid = True
    docker_version = _output(["docker", "version", "--format", "{{.Server.Version}}"])
    raw_version = _output([str(cli), "--version"]) if binary_valid and cli.is_file() else None
    match = re.search(r"\b\d+\.\d+\.\d+\b", raw_version or "")
    version = match.group() if match else None
    adapter_version = driver_for("codex" if args.profile == "codex-linux" else "claude").adapter_version(
        version or ""
    )
    unsupported = version is not None and not supports(adapter_version)
    if unsupported:
        cli_name = "codex" if args.profile == "codex-linux" else "claude"
        print(f"cli version not supported: {cli_name} {version}")
    try:
        binary_hash = binary_digest(cli.resolve()) if version else None
    except (OSError, ValueError):
        binary_hash = None
    available = bool(docker_version and version and binary_hash) and not unsupported
    profile = {
        "id": args.profile,
        "cli": "codex" if args.profile == "codex-linux" else "claude",
        "version": version,
        "os": "linux",
        "backend": "docker",
        "binary_sha256": binary_hash,
    }
    environment = {
        "kernel": platform.release(),
        "os": platform.system(),
        "docker": docker_version,
        "sandbox_image": None,
        "control_image": None,
        "limits": Limits().model_dump(),
        "date": datetime.now(UTC).isoformat(),
    }
    if available:
        try:
            docker = Docker("conformance")
            environment["sandbox_image"] = ensure_image(docker)
            environment["control_image"] = ensure_control_image(docker)
        except (DockerError, OSError):
            available = False
    out = args.out
    out.mkdir(parents=True, exist_ok=True)
    results = out / ".cases.jsonl"
    results.unlink(missing_ok=True)
    if available:
        package_name = "codex" if args.profile == "codex-linux" else "isolation"
        package = Path(__file__).resolve().parents[2] / "tests" / "conformance" / package_name
        env = {
            **os.environ,
            "YUCREW_CONFORMANCE_RESULTS": str(results.resolve()),
            "YUCREW_CONFORMANCE_CLI": str(cli.resolve()),
            "PYTHONDONTWRITEBYTECODE": "1",  # user dịch vụ không ghi được vào nơi cài
        }
        try:
            result = subprocess.run(
                [sys.executable, "-m", "pytest", str(package), "-q", "-p", "no:cacheprovider"],
                cwd=out,
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=900,
                check=False,
            )
            if result.returncode != 0:
                available = False
        except (OSError, subprocess.SubprocessError):
            available = False
    cases: list[dict[str, str]] = []
    if results.exists():
        try:
            cases = [json.loads(line) for line in results.read_text().splitlines()]
        except (OSError, ValueError):
            available = False
        finally:
            results.unlink(missing_ok=True)
    report = build_report(cases, available=available, profile=profile, environment=environment)
    write_report(report, out)
    return 0 if report["status"] == "certified" else 1


if __name__ == "__main__":
    sys.exit(main())
