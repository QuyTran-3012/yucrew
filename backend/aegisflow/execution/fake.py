"""Giữ tương thích lệnh worker giả."""

import os
import sys
from functools import cache
from pathlib import Path

from sqlalchemy import Engine

from aegisflow.api.blobs import BlobStore
from aegisflow.context import agent_versions
from aegisflow.context.config import ConfigError, load_context_config
from aegisflow.execution import fake_repositories, outbox
from aegisflow.execution.fake_adapter import FakeAdapter
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.orchestration.registry import load_registry
from aegisflow.orchestration.worker import main, run_until_idle
from aegisflow.settings import Settings


@cache
def _registry():
    return load_registry(Path(__file__).resolve().parents[3])


def drain(engine: Engine, store: BlobStore, *, limit: int = 50) -> int:
    repositories = outbox.drain(
        engine, fake_repositories.handlers(), give_up=fake_repositories.give_up_handlers(), limit=limit
    )
    registry = _registry()
    root = Path(__file__).resolve().parents[3]
    settings = Settings.from_env(
        os.environ
        | {
            "YUCREW_DATABASE_URL": engine.url.render_as_string(hide_password=False),
            "YUCREW_DATA_DIR": str(store.root),
        }
    )
    try:
        config = load_context_config(root, registry, settings.parsed_skill_roots())
    except (ConfigError, OSError):
        config = None
    bundle = agent_versions.installed_bundle(root, settings) if config else None
    if bundle is not None:
        with engine.begin() as conn:
            agent_versions.save(conn, bundle, "installed", bundle.version)
    return repositories + run_until_idle(
        engine,
        store,
        FakeAdapter(registry),
        registry,
        EnginePolicy(subject_version=bundle.version if bundle else None),
        limit=limit,
    )


if __name__ == "__main__":
    sys.exit(main())
