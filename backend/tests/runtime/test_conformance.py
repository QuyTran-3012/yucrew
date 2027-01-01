import hashlib
import json
import re
import sys
from pathlib import Path

import pytest

from aegisflow.admin.owner import OwnerError
from aegisflow.admin.runtime import validate_report
from aegisflow.contracts.base import canonical_json
from aegisflow.runtime.conformance import (
    CASE_IDS,
    CODEX_CASES,
    build_report,
    main,
    write_report,
)


def records():
    return [{"id": case, "status": "pass"} for case in CASE_IDS]


def test_complete_report_is_accepted():
    report = build_report(records(), available=True)
    assert report["status"] == "certified"
    validate_report(report)


def test_profile_cases_and_exception_are_in_digest_and_markdown(tmp_path):
    codex_profile = {"id": "codex-linux", "cli": "codex"}
    cases = [{"id": case, "status": "pass"} for case in CODEX_CASES]
    report = build_report(cases, available=True, profile=codex_profile)
    assert report["status"] == "certified"
    assert report["exceptions"] == ["codex-mcp-resources"]
    validate_report(report)
    write_report(report, tmp_path)
    assert "## Ngoại lệ" in (tmp_path / "report.md").read_text()
    assert "Codex luôn cho model thấy ba công cụ dư" in (tmp_path / "report.md").read_text()


def test_claude_report_keeps_legacy_shape():
    report = build_report(records(), available=True, profile={"id": "claude-linux"})
    assert "exceptions" not in report


def test_profile_specific_cases_are_required():
    codex = build_report(records(), available=True, profile={"id": "codex-linux"})
    claude = build_report(
        [{"id": case, "status": "pass"} for case in CODEX_CASES],
        available=True,
        profile={"id": "claude-linux"},
    )
    assert codex["status"] != "certified"
    assert claude["status"] != "certified"
    for report in (codex, claude):
        with pytest.raises(OwnerError):
            validate_report(report)


@pytest.mark.parametrize("mutation", ["missing", "skip", "failed", "unknown", "duplicate"])
def test_incomplete_cases_cannot_be_certified(mutation):
    cases = records()
    if mutation == "missing":
        cases.pop()
    elif mutation == "skip":
        cases[0]["status"] = "skipped"
    elif mutation == "failed":
        cases[0]["status"] = "fail"
    elif mutation == "unknown":
        cases.append({"id": "unknown", "status": "pass"})
    else:
        cases.append(cases[0])
    report = build_report(cases, available=True)
    assert report["status"] != "certified"
    with pytest.raises(OwnerError):
        validate_report(report)


def test_failed_and_unrun_cases_have_stable_reason_codes():
    cases = records()
    cases[0]["status"] = "fail"
    cases.pop()
    report = build_report(cases, available=False)
    by_id = {case["id"]: case for case in report["cases"]}
    assert by_id[CASE_IDS[0]]["reason_code"] == "case_failed"
    assert by_id[CASE_IDS[-1]]["reason_code"] == "not_run"
    assert by_id[CASE_IDS[1]]["reason_code"] == "passed"


def test_missing_dependency_is_blocked():
    report = build_report(records(), available=False)
    assert report["status"] == "blocked"
    with pytest.raises(OwnerError):
        validate_report(report)


def test_edited_report_rejected():
    report = build_report(records(), available=True)
    report["status"] = "blocked"
    with pytest.raises(OwnerError):
        validate_report(report)


def test_forged_incomplete_report_rejected():
    report = build_report(records()[:-1], available=True)
    report["status"] = "certified"
    report["digest"] = hashlib.sha256(
        canonical_json({k: v for k, v in report.items() if k != "digest"})
    ).hexdigest()
    with pytest.raises(OwnerError):
        validate_report(report)


def test_report_files_do_not_contain_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", "/sensitive/home/path")
    write_report(build_report([], available=False), tmp_path)
    for name in ("report.json", "report.md"):
        assert "/sensitive/home/path" not in (tmp_path / name).read_text()
    assert json.loads((tmp_path / "report.json").read_text())["status"] == "blocked"


@pytest.mark.parametrize("missing", ["docker", "cli"])
def test_run_without_docker_or_cli_is_blocked(tmp_path, monkeypatch, missing):
    binary = tmp_path / "claude"
    if missing == "docker":
        binary.write_text("#!/bin/sh\necho '2.1.332 (Claude Code)'\n")
        binary.chmod(0o700)
        monkeypatch.setenv("PATH", "/nonexistent")
    monkeypatch.setattr("sys.argv", ["conformance", "--cli", str(binary), "--out", str(tmp_path / "out")])
    assert main() == 1
    report = json.loads((tmp_path / "out/report.json").read_text())
    assert report["status"] == "blocked"
    assert {case["status"] for case in report["cases"]} == {"blocked"}


@pytest.mark.parametrize(
    "cli,version,profile_id", [("claude", "99.0.0", "claude-linux"), ("codex", "99.0.0", "codex-linux")]
)
def test_unsupported_cli_version_skips_cases_and_reports_reason(
    tmp_path, monkeypatch, capsys, cli, version, profile_id
):
    from aegisflow.runtime import conformance

    binary = tmp_path / cli
    binary.write_bytes(b"fake cli")
    binary.chmod(0o700)
    monkeypatch.setattr(conformance, "find_codex_binary", lambda path: path)
    monkeypatch.setattr(conformance, "_output", lambda argv: "24.0.0" if argv[0] == "docker" else version)
    monkeypatch.setattr(
        sys,
        "argv",
        ["conformance", "--cli", str(binary), "--profile", profile_id, "--out", str(tmp_path / "out")],
    )
    assert main() == 1
    assert capsys.readouterr().out.strip() == "cli_version_unknown"
    report = json.loads((tmp_path / "out/report.json").read_text())
    assert report["status"] == "blocked"
    assert all(case["status"] == "blocked" for case in report["cases"])


def test_package_has_exactly_one_test_per_case():
    package = Path(__file__).parents[1] / "conformance/isolation"
    found = re.findall(
        r'pytest\.mark\.case\("([^"]+)"\)', "".join(p.read_text() for p in package.glob("test_*.py"))
    )
    assert sorted(found) == sorted(CASE_IDS)


@pytest.mark.parametrize(
    ("profile", "cli_name", "package_name"),
    [
        ("claude-linux", "claude", "isolation"),
        ("codex-linux", "codex", "codex"),
    ],
)
def test_runner_uses_profile_binary_package_and_environment(
    tmp_path, monkeypatch, profile, cli_name, package_name
):
    from types import SimpleNamespace

    from aegisflow.runtime import conformance

    binary = tmp_path / cli_name
    binary.write_bytes(b"\x7fELFfake")
    binary.chmod(0o700)
    calls = []

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs))
        if argv[:2] == ["docker", "version"]:
            return SimpleNamespace(stdout="27.0.0", returncode=0)
        if argv[-1:] == ["--version"]:
            return SimpleNamespace(stdout="0.171.0" if profile == "codex-linux" else "2.1.332", returncode=0)
        env = kwargs["env"]
        Path(env["YUCREW_CONFORMANCE_RESULTS"]).write_text(
            json.dumps(
                {"id": next(iter(CODEX_CASES if profile == "codex-linux" else CASE_IDS)), "status": "pass"}
            )
            + "\n"
        )
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(conformance.subprocess, "run", fake_run)
    monkeypatch.setattr(conformance, "ensure_image", lambda _: "sandbox")
    monkeypatch.setattr(conformance, "ensure_control_image", lambda _: "control")
    monkeypatch.setattr(
        "sys.argv",
        ["conformance", "--cli", str(binary), "--profile", profile, "--out", str(tmp_path / "out")],
    )
    assert main() == 1
    package_call = calls[-1]
    assert str(Path(__file__).parents[1] / f"conformance/{package_name}") in package_call[0]
    assert package_call[1]["env"]["YUCREW_CONFORMANCE_CLI"] == str(binary.resolve())
    report = json.loads((tmp_path / "out/report.json").read_text())
    assert report["profile"]["id"] == profile
    assert report["profile"]["cli"] == cli_name


def test_unresolvable_codex_binary_writes_blocked_report(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "sys.argv",
        [
            "conformance",
            "--cli",
            str(tmp_path / "missing-codex"),
            "--profile",
            "codex-linux",
            "--out",
            str(tmp_path / "out"),
        ],
    )
    assert main() == 1
    report = json.loads((tmp_path / "out/report.json").read_text())
    assert report["status"] == "blocked"
    assert report["profile"] == {
        "id": "codex-linux",
        "cli": "codex",
        "version": None,
        "os": "linux",
        "backend": "docker",
        "binary_sha256": None,
    }


def test_code_map_requires_current_certified_report():
    from aegisflow.runtime.conformance import certified_code_map

    profile = {"id": "claude-linux"}
    current = build_report(records(), available=True, profile=profile)
    assert certified_code_map(current, current["digest"], "claude-linux")
    assert not certified_code_map(current, "0" * 64, "claude-linux")
    assert not certified_code_map(current, current["digest"], "codex-linux")
    old_cases = [case for case in records() if case["id"] != "code-map-tool"]
    old = {"status": "certified", "profile": profile, "cases": old_cases, "environment": {}}
    old["digest"] = hashlib.sha256(canonical_json(old)).hexdigest()
    validate_report(old)
    assert not certified_code_map(old, old["digest"], "claude-linux")
    current["cases"][0]["status"] = "fail"
    assert not certified_code_map(current, current["digest"], "claude-linux")


def test_legacy_codex_report_still_loads_without_code_map():
    from aegisflow.runtime.conformance import certified_code_map

    profile = {"id": "codex-linux", "cli": "codex"}
    report = build_report(
        [{"id": case, "status": "pass"} for case in CODEX_CASES], available=True, profile=profile
    )
    report["cases"] = [case for case in report["cases"] if case["id"] != "code-map-tool"]
    report.pop("digest")
    report["digest"] = hashlib.sha256(canonical_json(report)).hexdigest()
    validate_report(report)
    assert not certified_code_map(report, report["digest"], "codex-linux")
