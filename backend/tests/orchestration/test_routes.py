from pathlib import Path
from types import SimpleNamespace

from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.orchestration.routes import stage_routes
from aegisflow.settings import Settings
from tests.orchestration.conftest import REGISTRY


def test_routes_expose_default_without_fallback():
    settings = Settings(database_url="test", data_dir=Path("/tmp"))
    stage = next(s for s in REGISTRY.stages.values() if s.cli and s.model_tier)
    assert stage.cli is not None and stage.model_tier is not None
    cli = stage.cli.default
    provider = {"claude": "anthropic", "codex": "openai"}[cli]
    account = SimpleNamespace(id="configured", provider=provider, label="Test account", status="active")
    policy = EnginePolicy(account_ids=((cli, "configured"),))
    result = next(
        r for r in stage_routes(REGISTRY, settings, {}, (account,), policy) if r.label == stage.label
    )
    assert result.cli == cli
    assert result.model == settings.model_for(cli, stage.model_tier)
    assert result.account is not None
    assert result.account.model_dump() == {
        "id": "configured",
        "label": "Test account",
        "status": "active",
    }
    assert result.reason is None
    assert set(result.model_dump()) == {"id", "label", "cli", "model", "account", "reason"}


def test_routes_report_missing_default_account():
    settings = Settings(database_url="test", data_dir=Path("/tmp"))
    stage = next(s for s in REGISTRY.stages.values() if s.cli and s.model_tier)
    assert stage.cli is not None
    policy = EnginePolicy(account_ids=((stage.cli.default, "absent-account"),))
    result = next(r for r in stage_routes(REGISTRY, settings, {}, (), policy) if r.label == stage.label)
    assert result.account is not None
    assert result.account.model_dump() == {"id": "absent-account", "label": "", "status": "missing"}
