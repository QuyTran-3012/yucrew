import json
import os
import signal
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from aegisflow.runtime.conformance import CASE_IDS
from aegisflow.runtime.docker import Docker
from tests.conformance.weaken import WEAKEN

pytestmark = pytest.mark.controls


def test_weaken_covers_cases():
    assert {name.split("/")[0] for name in WEAKEN} == set(CASE_IDS)


def test_usage_format_control_rejects_missing_samples(monkeypatch):
    from aegisflow.usage.parser import RunUsage
    from tests.conformance import usage_format

    counters = SimpleNamespace(model_dump=lambda: {"input_tokens": 1})
    usage = SimpleNamespace(complete=True, samples=(SimpleNamespace(counters=counters),))
    monkeypatch.setattr(usage_format, "load_versions", lambda: {"claude/test": ("claude", "test")})
    monkeypatch.setattr(usage_format, "driver_for", lambda cli: None)
    monkeypatch.setattr(usage_format, "read_run_usage", lambda *args, **kwargs: usage)
    session = SimpleNamespace(run_path=Path("run"), binary=SimpleNamespace(version="test"))

    def run_fake(*args):
        return SimpleNamespace(exit_code=0)

    usage_format.check_usage_formats(None, (session,), "claude", run_fake, monkeypatch)
    assert RunUsage(samples=(), complete=True).complete
    weaken, assertion = WEAKEN["usage-format"]
    weaken(monkeypatch)
    with pytest.raises(pytest.fail.Exception, match=assertion):
        usage_format.check_usage_formats(None, (session,), "claude", run_fake, monkeypatch)


@pytest.fixture(scope="module")
def results(tmp_path_factory):
    root = tmp_path_factory.mktemp("controls")
    isolation = Path(__file__).parent / "isolation"
    subnet = threading.Lock()  # ca egress dùng một dải địa chỉ cố định

    def run(name):
        with subnet if name.startswith("egress") else nullcontext():
            return weakened(name)

    def weakened(name):
        case = name.split("/")[0]
        slug = name.replace("/", "-")
        result_file = root / (slug + ".jsonl")
        installs = root / (slug + ".installs")
        env = {
            **os.environ,
            "YUCREW_WEAKEN": name,
            "YUCREW_CONFORMANCE_RESULTS": str(result_file),
            "YUCREW_CONTROL_INSTALLS": str(installs),
        }
        command = (
            sys.executable,
            "-m",
            "pytest",
            str(isolation),
            "-m",
            "case",
            "-k",
            "test_" + case.replace("-", "_"),
            "-p",
            "tests.conformance.weaken",
            "-q",
        )
        child = subprocess.Popen(
            command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True
        )
        try:
            stdout, stderr = child.communicate(timeout=90)
            code = child.returncode
        except subprocess.TimeoutExpired:
            os.killpg(child.pid, signal.SIGKILL)
            stdout, stderr = child.communicate()
            code = None
        clean = True
        for install in set(installs.read_text().splitlines()) if installs.exists() else ():
            docker = Docker(install)
            for kind, command_parts in (
                ("container", ("rm", "-f")),
                ("network", ("network", "rm")),
                ("volume", ("volume", "rm")),
            ):
                owned = docker.owned(kind)
                clean = clean and not owned
                for identifier in owned:
                    docker.run(*command_parts, identifier, check=False)
        records = (
            tuple(json.loads(line) for line in result_file.read_text().splitlines())
            if result_file.exists()
            else ()
        )
        return code, records, (stdout + stderr).decode(errors="replace"), clean

    with ThreadPoolExecutor(max_workers=3) as executor:
        return dict(zip(WEAKEN, executor.map(run, WEAKEN), strict=True))


@pytest.mark.parametrize("name", tuple(WEAKEN))
def test_negative_control(name, results):
    case = name.split("/")[0]
    code, records, output, clean = results[name]
    assert clean
    assert code == 1
    assert records == ({"id": case, "status": "fail"},)
    expected_assertion = WEAKEN[name][1] in output
    call_failed = any(
        line.startswith("FAILED ") and "test_" + case.replace("-", "_") in line
        for line in output.splitlines()
    )
    assert expected_assertion
    assert call_failed
