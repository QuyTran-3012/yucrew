from pathlib import Path

import pytest
from sqlalchemy import text

from aegisflow.api.agent_registry import _settings
from aegisflow.api.errors import ApiError
from aegisflow.ask_manager.access import Scope
from aegisflow.ask_manager.agent_tools import AgentConfigArgs, agent_config
from aegisflow.ask_manager.sources import unavailable
from aegisflow.context import agent_versions as av


def test_registry_values_and_read_only(db, engine, owner, settings):
    bundle = av.installed_bundle(Path(__file__).resolve().parents[3], settings)
    loaded = av.materialize(bundle)
    with engine.begin() as conn:
        av.save(conn, bundle, "installed", bundle.version)
    scope = Scope(actor_id=owner, is_owner=True, project_id=None, project_ids=())
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        result = agent_config(conn, scope, AgentConfigArgs(), bundle)
        expected = []
        for key, stage in sorted(loaded.registry.stages.items()):
            if stage.kind == "llm":
                s = _settings(loaded, key)
                expected.append(
                    (
                        key,
                        stage.role,
                        s.modelTier,
                        ", ".join(s.cliOrder),
                        s.tokenLimit,
                        s.minutes,
                        sum(x.enabled for x in s.skills),
                    )
                )
        assert result.rows == tuple(expected[:20])
        assert result.more == (len(expected) > 20)
        assert not unavailable(conn, owner, result.sources)
        stage = expected[0][0]
        detail = agent_config(conn, scope, AgentConfigArgs(stage=stage), bundle)
        assert detail.text == _settings(loaded, stage).prompt[:6000]


def test_errors(db, engine, owner, settings, monkeypatch):
    bundle = av.installed_bundle(Path(__file__).resolve().parents[3], settings)
    scope = Scope(actor_id=owner, is_owner=True, project_id=None, project_ids=())
    manager = scope.model_copy(update={"is_owner": False})
    with engine.begin() as conn:
        with pytest.raises(ApiError) as missing:
            agent_config(conn, scope, AgentConfigArgs(), bundle)
        assert missing.value.code == "snapshot_missing"
        av.save(conn, bundle, "installed", bundle.version)
        for args, who in [
            (AgentConfigArgs(stage="unknown"), scope),
            (AgentConfigArgs(version="unknown"), scope),
            (AgentConfigArgs(), manager),
        ]:
            with pytest.raises(ApiError):
                agent_config(conn, who, args, bundle)

        def broken(*args):
            raise av.AgentVersionError("snapshot_corrupt")

        monkeypatch.setattr(av, "load", broken)
        with pytest.raises(ApiError) as corrupt:
            agent_config(conn, scope, AgentConfigArgs(), bundle)
        assert corrupt.value.code == "snapshot_corrupt"


def test_compare_three_changes_and_sources(db, engine, owner, settings, monkeypatch):
    bundle = av.installed_bundle(Path(__file__).resolve().parents[3], settings)
    loaded = av.materialize(bundle)
    stage = next(iter(loaded.config.prompts))
    edited = av.apply_changes(
        bundle,
        av.Changes(
            prompts={stage: "A different prompt."},
            token_limit={stage: 1},
        ),
    )
    from aegisflow.api.agent_registry import RegistrySkillView
    from aegisflow.ask_manager import agent_tools

    def with_skill(obj, key):
        result = _settings(obj, key)
        if key == stage and obj.version == edited.version:
            skill = RegistrySkillView(id="example", summary="", available=True, reason=None, enabled=True)
            return result.model_copy(update={"skills": (*result.skills, skill)})
        return result

    monkeypatch.setattr(agent_tools, "_settings", with_skill)
    scope = Scope(actor_id=owner, is_owner=True, project_id=None, project_ids=())
    with engine.begin() as conn:
        av.save(conn, bundle, "installed", bundle.version)
        av.save(conn, edited, "edited", bundle.version)
        result = agent_config(
            conn,
            scope,
            AgentConfigArgs(stage=stage, version=edited.version, compare_to=bundle.version),
            bundle,
        )
        assert {row[1] for row in result.rows} == {"prompt", "skills", "token_limit"}
        assert len(result.rows) == 3
        assert result.text is not None
        assert "A different prompt." in result.text
        assert not unavailable(conn, owner, result.sources)
        all_stages = agent_config(
            conn, scope, AgentConfigArgs(version=edited.version, compare_to=bundle.version), bundle
        )
        assert all_stages.text is None
        assert len(all_stages.rows) == 3


def test_mask_before_cut_and_diff(db, engine, owner, settings, monkeypatch):
    from aegisflow.ask_manager import agent_tools

    bundle = av.installed_bundle(Path(__file__).resolve().parents[3], settings)
    loaded = av.materialize(bundle)
    stage = next(iter(loaded.config.prompts))
    secret = "sk-" + "a" * 48
    original_settings = agent_tools._settings
    prompt = "x" * 5988 + "\n" + secret + "\n" + "\n".join(f"line {i}" for i in range(200))

    before = "old\n" * 200

    def fake_settings(obj, key):
        view = original_settings(obj, key)
        if key == stage:
            return view.model_copy(update={"prompt": prompt if obj is loaded else before})
        return view

    scope = Scope(actor_id=owner, is_owner=True, project_id=None, project_ids=())
    with engine.begin() as conn:
        av.save(conn, bundle, "installed", bundle.version)
        monkeypatch.setattr(agent_tools, "_settings", fake_settings)
        monkeypatch.setattr(
            av, "load", lambda conn, version: loaded if version == bundle.version else av.materialize(bundle)
        )
        detail = agent_config(conn, scope, AgentConfigArgs(stage=stage), bundle)
        assert "aaaa" not in str(detail) and "sk-" not in str(detail)
        assert detail.text is not None
        assert detail.text.endswith("[cut]")
        diff = agent_config(conn, scope, AgentConfigArgs(stage=stage, compare_to="other"), bundle)
        assert "aaaa" not in str(diff)
        assert diff.text is not None
        assert diff.text.endswith("[cut]")
        assert len(diff.text.splitlines()) <= 81
        prompt = "\n".join(f"new line {i}" for i in range(200))
        long_diff = agent_config(conn, scope, AgentConfigArgs(stage=stage, compare_to="other"), bundle)
        assert long_diff.text is not None
        assert len(long_diff.text.splitlines()) == 81
        assert long_diff.text.splitlines()[-1] == "[cut]"
        prompt, before = secret, "old"
        secret_diff = agent_config(conn, scope, AgentConfigArgs(stage=stage, compare_to="other"), bundle)
        assert secret_diff.text and "+" in secret_diff.text
        assert "aaaa" not in str(secret_diff)
