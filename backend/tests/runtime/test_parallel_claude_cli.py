"""Hai CliAdapter dùng CLI Claude thật và provider nội bộ giả."""

import threading
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import update

from aegisflow.db import tables as t
from aegisflow.runtime.claude_driver import ClaudeDriver
from aegisflow.runtime.control_image import ControlSpec, ensure_control_image
from aegisflow.runtime.controller import TestEndpoint
from aegisflow.runtime.login import LoginLoan
from aegisflow.runtime.provider_egress import Trust
from tests.orchestration.conftest import *  # noqa: F403
from tests.runtime.routed_lab import make_lab, session_root  # noqa: F401
from tests.usage.test_worker_budget import model_case  # noqa: F401


def test_two_expired_claude_adapters_renew_once(engine, docker, make_lab, monkeypatch, record_property):  # noqa: F811
    monkeypatch.syspath_prepend(str(Path(__file__).parent))
    from tests.runtime.claude_login_probe import Experiment

    first = make_lab()
    second = make_lab(name="b", account_id=first.account, network_name=first.network_name)
    root = first.root / "provider"
    root.mkdir()
    experiment = Experiment(root, Path(first.binary.path), ensure_control_image(docker))
    experiment.install = docker.install_id
    experiment.network = "parallel-login-" + docker.install_id
    record_property("cli_version", first.binary.version)
    account = first.data / "runtime/accounts" / first.account
    login = account / "login"
    login.mkdir(mode=0o700)
    argv, config = ControlSpec.argv, ClaudeDriver.session_config

    def local_argv(spec):
        args = argv(spec)
        assert experiment.ip is not None
        return (
            *args[:-1],
            "--dns",
            experiment.ip,
            "--add-host",
            "api.anthropic.com:" + experiment.ip,
            "--add-host",
            "platform.claude.com:" + experiment.ip,
            "--mount",
            f"type=bind,src={root / 'cert.pem'},dst=/ca.pem,readonly",
            args[-1],
        )

    def local_config(driver, session):
        result = config(driver, session)
        result["env"]["NODE_EXTRA_CA_CERTS"] = "/ca.pem"
        result["env"]["NO_PROXY"] = "127.0.0.1,api.anthropic.com,platform.claude.com"
        result["env"]["no_proxy"] = result["env"]["NO_PROXY"]
        return result

    @contextmanager
    def network(_):
        yield SimpleNamespace(internal=experiment.network, proxy_url="http://127.0.0.1:9")

    outcomes = []
    threads = []
    try:
        experiment.start()
        experiment.reset()
        experiment.credentials(login)
        (account / "token").unlink()
        with engine.begin() as conn:
            conn.execute(
                update(t.runtime_account)
                .where(t.runtime_account.c.id == first.account)
                .values(kind="claude_login", auth_style=None)
            )
        monkeypatch.setattr(ControlSpec, "argv", local_argv)
        monkeypatch.setattr(ClaudeDriver, "session_config", local_config)
        answered = LoginLoan.model_answered
        renewed = []

        def observed(loan):
            renewed.append(
                any(e["kind"] == "refresh_consume" and e["outcome"] == "ok" for e in experiment.events())
            )
            answered(loan)

        monkeypatch.setattr(LoginLoan, "model_answered", observed)
        endpoint = TestEndpoint(origin="https://api.anthropic.com", trust=Trust(), network=experiment.network)
        for lab in (first, second):
            thread = threading.Thread(
                target=lambda current=lab: outcomes.append(
                    current.run(network=network, test_endpoint=endpoint)
                )
            )
            threads.append(thread)
            thread.start()
        for thread in threads:
            thread.join(120)
        assert all(not thread.is_alive() for thread in threads)
        assert outcomes == ["accepted", "accepted"]
        # Chia sẻ trước khi làm mới xong thì hai CLI tranh cùng một refresh token.
        assert renewed and all(renewed)
        events = experiment.events()
        assert sum(e["kind"] == "refresh_enter" for e in events) == 1
        assert sum(e["kind"] == "refresh_consume" and e["outcome"] == "ok" for e in events) == 1
        assert (login / ".credentials.json").is_file()
        assert tuple((account / "login.runs").iterdir()) == ()
    finally:
        (root / "release").touch()
        for thread in threads:
            thread.join(30)
        experiment.close()
