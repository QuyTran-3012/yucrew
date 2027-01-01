from contextlib import nullcontext
from datetime import UTC, datetime
from hashlib import sha256
from types import SimpleNamespace
from typing import cast

import pytest
from sqlalchemy import Engine, delete, insert

from aegisflow.contracts.entities import ErrorKind
from aegisflow.db.tables import runtime_profile
from aegisflow.execution import claude_build
from aegisflow.execution.adapter import StageInput, StageResult
from aegisflow.execution.claude_build import claude_builder
from aegisflow.runtime.binding import BindingError
from aegisflow.runtime.docker import Docker
from aegisflow.settings import Settings


@pytest.mark.parametrize("execution", ["simulated", "claude"])
def test_worker_main_selects_adapter_and_shares_resources(monkeypatch, tmp_path, execution):
    import sys

    from aegisflow.execution.fake_adapter import FakeAdapter
    from aegisflow.execution.routed_adapter import RoutedAdapter
    from aegisflow.orchestration import worker

    engine = SimpleNamespace(begin=lambda: nullcontext(object()))
    docker = Docker("install")
    monkeypatch.setattr(docker, "owned", lambda kind: ())
    registry = SimpleNamespace()
    config = SimpleNamespace()
    settings = Settings(
        database_url="postgresql://unused",
        data_dir=tmp_path,
        execution=execution,
        claude_account="account" if execution == "claude" else None,
    )
    captured = {}

    class Service:
        worker_id = "test-worker"

        def __init__(self, *args, **kwargs):
            captured["service"] = (args, kwargs)

        def run(self, once):
            captured["once"] = once

    monkeypatch.setattr(sys, "argv", ["worker", "--once"])
    monkeypatch.setattr(worker.Settings, "from_env", classmethod(lambda cls, environ: settings))
    monkeypatch.setattr(worker, "load_registry", lambda root: registry)
    monkeypatch.setattr(worker, "resolve_effective_settings", lambda _conn, settings: settings)
    monkeypatch.setattr(worker, "run_revision", lambda _conn: 0)
    monkeypatch.setattr(worker, "mark_applied", lambda _conn, _service, _revision: None)
    monkeypatch.setattr(worker, "make_engine", lambda url: engine)
    monkeypatch.setattr(worker, "shutil", SimpleNamespace(which=lambda name: "docker"))
    monkeypatch.setattr(worker, "_install_id", lambda data_dir: "install")
    monkeypatch.setattr(worker, "Docker", lambda install_id: docker)
    monkeypatch.setattr(worker, "BlobStore", lambda data_dir: object())
    monkeypatch.setattr(worker, "WorkerService", Service)
    monkeypatch.setattr("aegisflow.ask_manager.service.ask_cycle", lambda *args: object())
    monkeypatch.setattr(worker, "load_context_config", lambda *args: config)
    monkeypatch.setattr(
        worker.agent_versions, "installed_bundle", lambda *args: SimpleNamespace(version="a" * 64)
    )
    monkeypatch.setattr(worker.agent_versions, "save", lambda *args: None)

    assert worker.main() == 0
    service_args, _ = captured["service"]
    assert service_args[0] is engine
    assert service_args[4].subject_version == "a" * 64
    assert service_args[5] == settings.database_url
    assert captured["once"] is True
    if execution == "simulated":
        assert isinstance(service_args[2], FakeAdapter)
    else:
        assert isinstance(service_args[2], RoutedAdapter)
        assert service_args[2].engine is engine
        assert service_args[2].config is config
    assert service_args[2] is not None


def _stage_input() -> StageInput:
    return StageInput.model_construct(attempt_id="attempt", request_id="request")


def test_no_docker_returns_auth_without_building_claude(monkeypatch, tmp_path):
    called = False

    def recorder(**kwargs):
        nonlocal called
        called = True

    monkeypatch.setattr("aegisflow.execution.claude_build.CliAdapter", recorder)
    settings = Settings(database_url="postgresql://unused", data_dir=tmp_path, claude_account="account")

    adapter = claude_builder(cast(Engine, SimpleNamespace()), settings, None)()
    result = adapter.run(_stage_input(), tmp_path, lambda: False)

    assert result.error_kind is ErrorKind.AUTH
    assert result.model_called is False
    assert called is False


@pytest.fixture
def recorded(monkeypatch):
    seen = {}

    class Recorder:
        def __init__(self, **options):
            seen.update(options)

        def run(self, *args):
            if isinstance(error := seen.get("model"), BaseException):
                raise error
            return StageResult(model_called=True)

    monkeypatch.setattr(claude_build, "CliAdapter", Recorder)
    return seen


def make(engine, tmp_path, path=None, **overrides):
    settings = Settings(
        database_url="postgresql://unused", data_dir=tmp_path, claude_account="account", claude_path=path
    )
    return claude_builder(engine, settings, cast(Docker, "docker"), **overrides)


def test_builder_maps_options_skills_and_overrides(monkeypatch, tmp_path, recorded):
    monkeypatch.setattr(claude_build, "ensure_image", lambda docker: "image")
    monkeypatch.setattr(claude_build, "skills_volume", lambda *args, image: (*args, image))
    build = make(cast(Engine, "engine"), tmp_path, binary=lambda: "cli", test_endpoint="http://model")
    skills = {"api": (tmp_path, "digest")}
    result = build(
        prompt="prompt", model="claude-sonnet", account_id="account", test_endpoint="lost", skills=skills
    ).run(_stage_input(), tmp_path, lambda: False)
    assert result.model_called
    assert recorded["engine"] == "engine" and recorded["account_id"] == "account"
    assert recorded["profile_id"] == "claude-linux" and recorded["driver"].cli == "claude"
    assert recorded["prompt"] == "prompt" and recorded["test_endpoint"] == "http://model"
    assert recorded["model"] == "claude-sonnet"
    assert recorded["binary"]() == "cli"
    assert recorded["skills"](None, "grant") == ("docker", "grant", skills, "image")
    with pytest.raises(BindingError):
        recorded["rebind"]("anything")
    build(model=None, account_id="account", skills={}).run(_stage_input(), tmp_path, lambda: False)
    assert recorded["skills"] is None


def test_error_after_the_model_was_called_is_not_auth(tmp_path, recorded):
    build = make(cast(Engine, "engine"), tmp_path, binary=lambda: "cli")
    with pytest.raises(ValueError, match="late"):
        build(model=ValueError("late"), account_id="account", skills={}).run(
            _stage_input(), tmp_path, lambda: False
        )


def test_no_account_never_reaches_the_cli(tmp_path, recorded):
    build = make(cast(Engine, "engine"), tmp_path, binary=lambda: "cli")
    result = build(model="claude-sonnet", skills={}).run(_stage_input(), tmp_path, lambda: False)
    assert (result.error_kind, result.model_called) == (ErrorKind.AUTH, False)
    assert not recorded


@pytest.mark.parametrize("state", ["none", "missing", "uncertified", "changed", "ok"])
def test_only_the_certified_binary_is_executed(engine, db, tmp_path, recorded, state):
    marker, cli = tmp_path / "ran", tmp_path / "claude"
    cli.write_text(f"#!/bin/sh\n: > {marker}\necho '2.1.0 (Claude Code)'\n")
    cli.chmod(0o755)
    digest = "0" * 64 if state == "changed" else sha256(cli.read_bytes()).hexdigest()
    with engine.begin() as conn:
        conn.execute(delete(runtime_profile))
        conn.execute(
            insert(runtime_profile).values(
                id="claude-linux",
                cli="claude",
                cli_version="2.1.0",
                os="linux",
                backend="docker",
                binary_sha256=digest,
                status="disabled" if state == "uncertified" else "enabled",
                report={},
                report_digest="d",
                certified_at=None if state == "uncertified" else datetime.now(UTC),
            )
        )
    path = {"none": None, "missing": tmp_path / "gone"}.get(state, cli)
    result = make(engine, tmp_path, path)(model=None, account_id="account", skills={}).run(
        _stage_input(), tmp_path, lambda: False
    )
    if state == "ok":
        assert result.model_called and marker.exists()
        assert recorded["binary"]().version == "2.1.0"
    else:
        assert (result.error_kind, result.model_called) == (ErrorKind.AUTH, False)
        assert not marker.exists() and not recorded


def test_codex_builder_uses_profile_account_driver_and_model(monkeypatch, tmp_path):
    captured = {}

    class Recorder:
        def __init__(self, **options):
            captured.update(options)

        def run(self, *args):
            return StageResult()

    monkeypatch.setattr(claude_build, "CliAdapter", Recorder)
    settings = Settings(
        database_url="postgresql://unused",
        data_dir=tmp_path,
        codex_path=tmp_path / "codex",
        codex_account="openai-account",
        codex_model_cheap="gpt-mini",
        codex_model_strong="gpt-pro",
    )
    build = claude_build.cli_builder(
        "codex", cast(Engine, "engine"), settings, cast(Docker, "docker"), binary=lambda: "certified"
    )
    build(model=settings.model_for("codex", "strong"), account_id="openai-account", skills={}).run(
        _stage_input(), tmp_path, lambda: False
    )
    assert captured["profile_id"] == "codex-linux"
    assert captured["account_id"] == "openai-account"
    assert captured["driver"].cli == "codex"
    assert captured["model"] == "gpt-pro"


def test_builders_omit_codex_without_configuration(tmp_path):
    built = claude_build.builders(
        cast(Engine, "engine"), Settings(database_url="postgresql://unused", data_dir=tmp_path), None
    )
    assert set(built) == {"claude"}


def test_codex_binary_is_resolved_before_inspection(monkeypatch, tmp_path):
    from contextlib import nullcontext

    from aegisflow.runtime import codex_driver
    from aegisflow.runtime.profiles import BinaryIdentity

    configured, resolved = tmp_path / "codex.js", tmp_path / "native-codex"
    calls: list[object] = []
    conn = SimpleNamespace(scalar=lambda statement: "a" * 64)
    engine = SimpleNamespace(connect=lambda: nullcontext(conn))
    monkeypatch.setattr(codex_driver, "find_codex_binary", lambda path: calls.append("find") or resolved)

    def inspect(path, run_version, *, expected_sha256):
        calls.append(("inspect", path, expected_sha256))
        return BinaryIdentity(path=str(path), sha256="a" * 64, version="0.171.0")

    monkeypatch.setattr(claude_build, "inspect_binary", inspect)
    result = claude_build._binary(cast(Engine, engine), configured, "codex-linux", "codex")()
    assert result.version == "0.171.0"
    assert calls == ["find", ("inspect", resolved, "a" * 64)]


@pytest.mark.parametrize("cli", ["claude", "codex"])
@pytest.mark.parametrize("chosen,override", [(None, None), ("pinned", None), ("pinned", "override")])
def test_account_argument_and_override_without_legacy_setting(tmp_path, recorded, cli, chosen, override):
    settings = Settings(database_url="postgresql://unused", data_dir=tmp_path)
    build = claude_build.cli_builder(
        cli,
        cast(Engine, "engine"),
        settings,
        cast(Docker, "docker"),
        binary=lambda: "certified",
        **({"account_id": override} if override else {}),
    )
    result = build(skills={}, **({"account_id": chosen} if chosen else {})).run(
        _stage_input(), tmp_path, lambda: False
    )
    if chosen is None:
        assert (result.error_kind, result.model_called) == (ErrorKind.AUTH, False)
        assert recorded == {}
    else:
        assert result.model_called
        assert recorded["account_id"] == (override or chosen)


def test_codex_builder_available_with_path_without_legacy_account(monkeypatch, tmp_path):
    monkeypatch.setattr(claude_build, "_binary", lambda *args: lambda: "certified")
    settings = Settings(database_url="postgresql://unused", data_dir=tmp_path, codex_path=tmp_path / "codex")
    assert "codex" in claude_build.builders(cast(Engine, "engine"), settings, cast(Docker, "docker"))
