"""Worker giả có điểm dừng để kiểm thử phục hồi."""

import argparse
import os
from pathlib import Path
from threading import Event

from sqlalchemy import select

from aegisflow.api.blobs import BlobStore
from aegisflow.db.engine import make_engine
from aegisflow.db.tables import stage_run
from aegisflow.execution.fake_adapter import FakeAdapter
from aegisflow.orchestration import execute, worker
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.orchestration.registry import load_registry


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--loop", action="store_true", required=True)
    parser.parse_args()
    directory = Path(os.environ["PROCESS_DIR"])
    registry = load_registry(Path(__file__).resolve().parents[3])
    engine = make_engine(os.environ["YUCREW_DATABASE_URL"])
    fake = FakeAdapter(registry)

    class SlowAdapter:
        def run(self, stage_input, output_dir, stop):
            with (directory / "calls").open("a") as log:
                log.write(
                    f"{stage_input.stage_id} {stage_input.task_key} {stage_input.generation} {os.getpid()}\n"
                )
            if stage_input.stage_id == os.environ.get("SLOW_STAGE"):
                (directory / f"{stage_input.stage_id}-{stage_input.generation}-{os.getpid()}").touch()
                while not (directory / "go").exists():
                    Event().wait(0.05)
            return fake.run(stage_input, output_dir, stop)

    original = execute.run_stage

    def run_stage(*args, **kwargs):
        result = original(*args, **kwargs)
        if result == "accepted" and os.environ.get("PAUSE_ACCEPT"):
            with engine.connect() as conn:
                stage = conn.scalar(select(stage_run.c.stage_id).where(stage_run.c.id == args[6]))
            if stage == os.environ["PAUSE_ACCEPT"]:
                (directory / "accepted").touch()
                while not (directory / "go").exists():
                    Event().wait(0.05)
        return result

    execute.run_stage = run_stage
    policy = EnginePolicy(
        heartbeat_s=int(os.environ["HEARTBEAT"]),
        lease_ttl_s=int(os.environ["LEASE_TTL"]),
        backoff_s=int(os.environ["BACKOFF"]),
        worker_lost_s=1,
        unclaimed_s=1,
    )
    worker.WorkerService(
        engine,
        BlobStore(Path(os.environ["YUCREW_DATA_DIR"])),
        SlowAdapter(),
        registry,
        policy,
        os.environ["YUCREW_DATABASE_URL"],
    ).run(False)


if __name__ == "__main__":
    main()
