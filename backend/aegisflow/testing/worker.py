"""Điểm vào worker dành riêng cho kiểm thử."""

import contextlib
import os
import socket
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import cast

from aegisflow.ask_manager import provider, service
from aegisflow.ask_manager.model_loop import Answerer
from aegisflow.orchestration import worker
from aegisflow.runtime import account_check
from aegisflow.skills_import import community_cycle
from aegisflow.skills_import.community_runner import CommunityResult
from aegisflow.testing.provider import fake_provider
from aegisflow.testing.server import valid_test_database
from aegisflow.testing.signin import fake_clis


@contextlib.contextmanager
def provider_checks(folder: Path) -> Iterator[None]:
    with fake_provider(folder) as (port, trust):
        original = account_check.run_check
        original_cycle = service.ask_cycle
        original_community = community_cycle.run
        community_cycle.run = lambda *args, **kwargs: CommunityResult(code="ok")

        def ask_cycle(*args, **kwargs):
            cycle = original_cycle(*args, **kwargs)

            def call(*call_args, **call_kwargs):
                return provider.call(
                    *call_args,
                    **call_kwargs,
                    trust=trust,
                    resolver=lambda *_a, **_k: socket.getaddrinfo("127.0.0.1", port, type=socket.SOCK_STREAM),
                )

            cast(Answerer, cycle.answer).call = call
            return cycle

        service.ask_cycle = ask_cycle

        def run_check(*args, **kwargs):
            return original(
                *args,
                **kwargs,
                trust=trust,
                resolver=lambda *_a, **_k: socket.getaddrinfo("127.0.0.1", port, type=socket.SOCK_STREAM),
            )

        account_check.run_check = run_check
        try:
            yield
        finally:
            account_check.run_check = original
            service.ask_cycle = original_cycle
            community_cycle.run = original_community


def main() -> int:
    url = os.environ.get("YUCREW_TEST_DATABASE_URL", "")
    if not valid_test_database(url):
        print("invalid_test_database")
        return 2
    with tempfile.TemporaryDirectory(prefix="aegisflow-provider-") as folder:
        paths = fake_clis(Path(folder))
        values = {
            "YUCREW_DATABASE_URL": url,
            "YUCREW_CLAUDE_PATH": str(paths["claude"]),
            "YUCREW_CODEX_PATH": str(paths["codex"]),
            "YUCREW_CLAUDE_MODEL_CHEAP": "light-model",
            "YUCREW_CLAUDE_MODEL_STRONG": "strong-model",
            "YUCREW_CODEX_MODEL_CHEAP": "light-model",
            "YUCREW_CODEX_MODEL_STRONG": "strong-model",
            "YUCREW_EXECUTION": "simulated",
        }
        previous = {key: os.environ.get(key) for key in values}
        os.environ.update(values)
        try:
            with provider_checks(Path(folder)):
                return worker.main()
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


if __name__ == "__main__":
    raise SystemExit(main())
