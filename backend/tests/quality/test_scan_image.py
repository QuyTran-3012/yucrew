import io
import os
import subprocess
import tarfile
from pathlib import Path

import pytest

from aegisflow.quality.errors import ReportRejected
from aegisflow.quality.scan_image import ScanTools, ensure_scan_image
from aegisflow.runtime.docker import Docker


class DockerStub(Docker):
    def __init__(self, *, existing: str | None = None) -> None:
        self.existing = existing
        self.builds: list[bytes] = []
        self.tags: list[str] = []
        self.calls: list[tuple[tuple[str, ...], float, bytes | None]] = []

    def labels(self, **values: str) -> list[str]:
        return [part for key, value in values.items() for part in ("--label", f"aegisflow.{key}={value}")]

    def run(self, *args: str, stdin: bytes | None = None, timeout: float = 30, check: bool = True):
        self.calls.append((args, timeout, stdin))
        if args[:3] == ("image", "inspect", "--format"):
            identifier = (
                self.existing if self.existing is not None else ("sha256:" + "b" * 64 if self.builds else "")
            )
            return subprocess.CompletedProcess(args, 0 if identifier else 1, stdout=identifier.encode())
        if args[:2] == ("image", "inspect"):
            return subprocess.CompletedProcess(args, 0, stdout=b"")
        if args[0] == "build":
            assert stdin is not None
            self.builds.append(stdin)
            self.tags.append(args[args.index("--tag") + 1])
            return subprocess.CompletedProcess(args, 0, stdout=b"")
        raise AssertionError(args)


def tools(tmp_path: Path) -> ScanTools:
    gitleaks = tmp_path / "gitleaks"
    git = tmp_path / "git"
    semgrep = tmp_path / "semgrep"
    gitleaks.write_bytes(b"gitleaks")
    git.write_bytes(b"git")
    package = semgrep / "lib/python3.12/site-packages/semgrep/console_scripts"
    package.mkdir(parents=True)
    (package / "entrypoint.py").write_bytes(b"entry")
    record = package.parents[1] / "semgrep-1.dist-info/RECORD"
    record.parent.mkdir()
    record.write_bytes(b"record")
    return ScanTools(gitleaks=gitleaks, git=git, semgrep_venv=semgrep)


def tar_bytes(data: bytes) -> dict[str, bytes]:
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
        return {
            member.name: (archive.extractfile(member) or io.BytesIO()).read()
            for member in archive.getmembers()
            if member.isfile()
        }


def test_context_is_identical_for_mtime_changes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    scan_tools = tools(tmp_path)
    library = tmp_path / "libc.so"
    library.write_bytes(b"libc")
    monkeypatch.setattr("aegisflow.quality.scan_image._ldd", lambda _: (library,))
    first = DockerStub()
    ensure_scan_image(first, scan_tools)
    for path in tmp_path.rglob("*"):
        if path.is_file():
            path.touch()
    second = DockerStub()
    ensure_scan_image(second, scan_tools)
    assert first.builds == second.builds


def test_changed_tool_content_changes_tag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    scan_tools = tools(tmp_path)
    library = tmp_path / "libc.so"
    library.write_bytes(b"libc")
    monkeypatch.setattr("aegisflow.quality.scan_image._ldd", lambda _: (library,))
    first = DockerStub()
    ensure_scan_image(first, scan_tools)
    scan_tools.gitleaks.write_bytes(b"changed")
    second = DockerStub()
    ensure_scan_image(second, scan_tools)
    assert first.tags != second.tags


def test_missing_tool_is_rejected_without_path(tmp_path: Path) -> None:
    scan_tools = tools(tmp_path)
    scan_tools.gitleaks.unlink()
    with pytest.raises(ReportRejected) as error:
        ensure_scan_image(DockerStub(), scan_tools)
    assert error.value.code == "scanner_missing"
    assert str(scan_tools.gitleaks) not in str(error.value)


def test_symlink_leaving_tool_directory_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    scan_tools = tools(tmp_path)
    library = tmp_path / "libc.so"
    library.write_bytes(b"libc")
    monkeypatch.setattr("aegisflow.quality.scan_image._ldd", lambda _: (library,))
    packages = scan_tools.semgrep_venv / "lib/python3.12/site-packages"
    link = packages / "link"
    link.symlink_to(packages / "semgrep/console_scripts/entrypoint.py")
    inside = DockerStub()
    ensure_scan_image(inside, scan_tools)
    assert tar_bytes(inside.builds[0])["sg/link"] == b"entry"
    link.unlink()
    link.symlink_to(library)
    monkeypatch.setattr("aegisflow.quality.scan_image._TAGS", {})
    outside = DockerStub()
    with pytest.raises(ReportRejected, match="scanner_missing"):
        ensure_scan_image(outside, scan_tools)
    assert not outside.builds


def test_second_scan_reads_no_tool_content(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    scan_tools = tools(tmp_path)
    library = tmp_path / "libc.so"
    library.write_bytes(b"libc")
    monkeypatch.setattr("aegisflow.quality.scan_image._ldd", lambda _: (library,))
    docker = DockerStub()
    image = ensure_scan_image(docker, scan_tools)
    monkeypatch.setattr("aegisflow.quality.scan_image._context", lambda _: pytest.fail("read again"))
    assert ensure_scan_image(docker, scan_tools) == image
    assert len(docker.builds) == 1


def test_existing_tag_is_reused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    scan_tools = tools(tmp_path)
    library = tmp_path / "libc.so"
    library.write_bytes(b"libc")
    monkeypatch.setattr("aegisflow.quality.scan_image._ldd", lambda _: (library,))
    docker = DockerStub(existing="sha256:" + "a" * 64)
    assert ensure_scan_image(docker, scan_tools) == docker.existing
    assert not docker.builds


def _real_tools() -> ScanTools:
    semgrep = Path(os.environ["YUCREW_TEST_SEMGREP"])
    return ScanTools(
        gitleaks=Path.home() / ".local/bin/gitleaks",
        git=Path(subprocess.check_output(("git", "--exec-path"), text=True).strip()) / "git",
        semgrep_venv=semgrep.parents[1],
    )


needs_real_scan = pytest.mark.skipif(
    not (Path.home() / ".local/bin/gitleaks").is_file()
    or not Path(os.environ.get("YUCREW_TEST_SEMGREP", "")).is_file(),
    reason="gitleaks or YUCREW_TEST_SEMGREP is not installed",
)


@needs_real_scan
def test_real_scan_image_runs_without_network(tmp_path: Path) -> None:
    try:
        subprocess.run(("docker", "version"), capture_output=True, timeout=120, check=True)
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        pytest.skip("docker is not available")
    docker = Docker("scan-image-test")
    image = ensure_scan_image(docker, _real_tools())
    assert ensure_scan_image(docker, _real_tools()) == image
    try:
        result = docker.run(
            "run",
            "--rm",
            "--pull",
            "never",
            "--network",
            "none",
            "--read-only",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,mode=1777",
            "--cap-drop",
            "ALL",
            "--user",
            "10001:10001",
            *docker.labels(role="scan-test"),
            image,
            "-c",
            "gitleaks version; semgrep --version --disable-version-check --metrics=off; git --version",
            timeout=120,
        )
    finally:
        for container in docker.owned("container", role="scan-test"):
            docker.run("rm", "-f", container, timeout=120)
    output = result.stdout.decode()
    assert "8.30.1" in output
    assert "1.190.0" in output
    assert "git version" in output
