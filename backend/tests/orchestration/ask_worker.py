"""Worker tiến trình với provider TLS và adapter giả."""

import os
import socket
from pathlib import Path
from threading import Event
from typing import cast
from uuid import uuid4

from aegisflow.api.blobs import BlobStore
from aegisflow.ask_manager import provider
from aegisflow.ask_manager.model_loop import Answerer
from aegisflow.ask_manager.service import ask_cycle
from aegisflow.db.engine import make_engine
from aegisflow.execution.fake_adapter import FakeAdapter
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.orchestration.registry import load_registry
from aegisflow.orchestration.worker import WorkerService
from aegisflow.runtime.provider_egress import Trust
from aegisflow.settings import Settings


def main():
    original_connect = socket.socket.connect

    def guarded(sock, address):
        if isinstance(address, tuple) and address[0] != "127.0.0.1":
            raise AssertionError("external connection")
        return original_connect(sock, address)

    socket.socket.connect = guarded
    directory = Path(os.environ["PROCESS_DIR"])
    root = Path(__file__).resolve().parents[3]
    registry = load_registry(root)
    engine = make_engine(os.environ["YUCREW_DATABASE_URL"])
    fake = FakeAdapter(registry)

    class Adapter:
        def run(self, stage_input, output_dir, stop):
            if stage_input.stage_id == os.environ["SLOW_STAGE"]:
                (directory / f"stage-{uuid4().hex}").touch()
                while not (directory / "go").exists() and not stop():
                    Event().wait(0.05)
            return fake.run(stage_input, output_dir, stop)

    settings = Settings(
        database_url=os.environ["YUCREW_DATABASE_URL"], data_dir=directory, codex_model_cheap="cheap"
    )
    cycle = ask_cycle(engine, settings, registry, None, None, root, "ask-" + uuid4().hex)
    original_call = provider.call

    def call(*args, **kwargs):
        return original_call(
            *args,
            **kwargs,
            trust=Trust(("127.0.0.1",), os.environ["CA_FILE"]),
            resolver=lambda host, port, *a, **kw: [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))
            ],
        )

    cast(Answerer, cycle.answer).call = call
    policy = EnginePolicy(heartbeat_s=1, lease_ttl_s=2, backoff_s=1, worker_lost_s=1, unclaimed_s=1)
    WorkerService(
        engine,
        BlobStore(directory / "artifacts"),
        Adapter(),
        registry,
        policy,
        os.environ["YUCREW_DATABASE_URL"],
        ask_cycle=cycle,
    ).run(False)


if __name__ == "__main__":
    main()
