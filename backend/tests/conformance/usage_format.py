import os

import pytest

from aegisflow.runtime.driver import driver_for
from aegisflow.runtime.run_usage import read_run_usage
from aegisflow.usage import parser
from aegisflow.usage.cli_versions import load_versions


def check_usage_formats(docker, case, cli: str, run_fake, monkeypatch) -> None:
    session = case[0]
    outcome = run_fake(docker, case)
    assert outcome.exit_code == 0
    version = os.environ.get("YUCREW_CHECK_CLI_VERSION", session.binary.version)
    formats = tuple(
        usage_format for key, usage_format in load_versions().items() if key.startswith(f"{cli}/")
    )
    assert formats
    actual = []
    for usage_format in set(formats):
        adapter_version = f"{cli}/{version}"
        monkeypatch.setitem(parser._VERSIONS, adapter_version, usage_format)
        usage = read_run_usage(
            session.run_path.parent, adapter_version=adapter_version, driver=driver_for(cli)
        )
        if not usage.complete or not usage.samples:
            pytest.fail(f"usage-lines-or-exit-code-differ: {usage_format}")
        actual.append(tuple(sample.counters.model_dump().items() for sample in usage.samples))
    assert all(sample == actual[0] for sample in actual), "usage-lines-differ-between-known-formats"
