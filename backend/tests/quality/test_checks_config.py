from pathlib import Path

import pytest

from aegisflow.quality.checks_config import load_checks
from aegisflow.quality.errors import ReportRejected


def test_load_checks_and_reject_tampering(tmp_path: Path) -> None:
    import shutil

    shutil.copytree(Path("config"), tmp_path / "config")
    checks = load_checks(tmp_path)
    assert checks.gitleaks.version == "8.30.1"
    (tmp_path / checks.gitleaks.ruleset).write_text("changed")
    with pytest.raises(ReportRejected, match="ruleset_invalid"):
        load_checks(tmp_path)


@pytest.mark.parametrize("change", ["unknown", "missing"])
def test_load_checks_rejects_invalid_config(tmp_path: Path, change: str) -> None:
    import shutil

    shutil.copytree(Path("config"), tmp_path / "config")
    if change == "unknown":
        with (tmp_path / "config/checks.yaml").open("a") as stream:
            stream.write("\nunknown: true\n")
    else:
        (tmp_path / "config/scan/gitleaks.toml").unlink()
    with pytest.raises(ReportRejected, match="ruleset_invalid"):
        load_checks(tmp_path)


def test_ignore_file_must_be_empty(tmp_path: Path) -> None:
    import shutil

    shutil.copytree(Path("config"), tmp_path / "config")
    (tmp_path / "config/scan/empty").write_text("ignored")
    with pytest.raises(ReportRejected, match="ruleset_invalid"):
        load_checks(tmp_path)
