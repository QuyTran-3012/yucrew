# library-expected: templates/cli_test.py::test_cli
from pathlib import Path
import pytest
from sample import main


def test_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "input.txt"
    path.write_text("xin chào", encoding="utf-8")
    assert main([str(path)]) == 0
    assert capsys.readouterr().out == "xin chào\n"
    assert main([str(tmp_path / "missing")]) == 1
    assert "missing" in capsys.readouterr().err
    assert main([]) == 2
    assert capsys.readouterr().err != ""
    path.write_bytes(b"\xff")
    assert main([str(path)]) == 1
