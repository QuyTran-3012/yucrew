"""Dựng vòng hỏi cho worker."""

from copy import copy
from dataclasses import replace
from functools import partial
from types import SimpleNamespace

from aegisflow.ask_manager import provider
from aegisflow.ask_manager.access import Scope
from aegisflow.ask_manager.catalogue import Context
from aegisflow.ask_manager.jobs import AskCycle
from aegisflow.ask_manager.model_loop import Answerer
from aegisflow.evaluation.subject import installed_subject
from aegisflow.execution.claude_build import certified_binary
from aegisflow.library import bundled as bundled_library
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.orchestration.selector import model_defaults, settings_model_defaults
from aegisflow.orchestration.worker import _install_id
from aegisflow.runtime.docker import Docker


class SettingsAnswerer(Answerer):
    def __init__(self, *args, settings, **kwargs):
        super().__init__(*args, **kwargs)
        self.settings = settings

    def __call__(self, claimed, still_mine):
        from aegisflow.effective_settings import effective

        with self.engine.connect() as conn:
            current = effective(conn, self.settings)
        answer = copy(self)
        answer.context = replace(self.context, timezone=current.timezone)
        return super(SettingsAnswerer, answer).__call__(claimed, still_mine)


def ask_cycle(engine, settings, registry, config, bundle, root, worker_id) -> AskCycle:
    budget = settings.budget_policy()
    state = SimpleNamespace(
        engine=engine,
        registry=registry,
        context_config=config,
        subject=installed_subject(
            config, settings, root, library_policy=bundled_library.policy(root, settings)
        )
        if config
        else None,
        budget_policy=budget,
    )
    # Phạm vi tạm; Answerer thay bằng quyền hiện tại của người hỏi.
    scope = Scope(actor_id="placeholder", is_owner=False, project_id=None, project_ids=())
    context = Context(scope, registry, state, budget.timezone, settings.data_dir, bundle)
    defaults = model_defaults(EnginePolicy(model_defaults=settings_model_defaults(settings)))
    return AskCycle(
        engine,
        worker_id,
        SettingsAnswerer(
            engine,
            context,
            settings.data_dir,
            defaults,
            budget,
            settings=settings,
            call=answer_call(engine, settings),
        ),
    )


def answer_call(engine, settings):
    return partial(
        provider.call,
        docker=Docker(_install_id(settings.data_dir)),
        binaries={
            cli: certified_binary(engine, path, f"{cli}-linux", cli)
            for cli, path in (("claude", settings.claude_path), ("codex", settings.codex_path))
            if path is not None
        },
    )
