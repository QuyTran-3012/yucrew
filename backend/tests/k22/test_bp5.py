"""Thứ tự và digest của mẫu SQL."""

import importlib.util
from pathlib import Path

from aegisflow.library.receipts import samples


def test_sql_template_setup_is_in_digest_and_runs_first():
    path = Path(__file__).resolve().parents[3] / "tools/library/sample_runner.py"
    spec = importlib.util.spec_from_file_location("bp5_runner", path)
    assert spec and spec.loader
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    item = {
        "path_pattern": "database/migrations/create.sql",
        "content": "SELECT 2;",
        "test": "templates/table.test.sql",
        "placeholders": [],
    }
    files = {item["test"]: "SELECT 1;\n-- library-template\nSELECT 3;"}
    values = runner.template_files(item, files)
    assert list(values.values()) == ["SELECT 1;\n", "SELECT 2;", "SELECT 3;"]
    sample = samples("template", item, files)[0]
    assert sample.samples_digest == runner.sha(runner.canonical(values))
    changed = {item["test"]: "SELECT 4;\n-- library-template\nSELECT 3;"}
    assert samples("template", item, changed)[0].samples_digest != sample.samples_digest
