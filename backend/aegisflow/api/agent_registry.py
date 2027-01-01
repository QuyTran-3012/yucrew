"""Đọc cấu hình agent có hiệu lực và lịch sử thay đổi."""

from contextlib import suppress
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import select

from aegisflow.api.errors import ApiError
from aegisflow.api.evaluation_versions import OBJECT_ID
from aegisflow.api.security import require_actor
from aegisflow.api.sessions import Actor
from aegisflow.context.agent_bundle import AgentVersionError, LoadedVersion
from aegisflow.context.agent_versions import (
    AgentVersionState,
    load,
    load_for_display,
    load_installed,
    version_state,
)
from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.evaluation import pointer
from aegisflow.execution.claude_build import CERTIFIED

router = APIRouter()


class RegistrySkillView(Contract):
    id: str
    summary: str
    available: bool
    reason: str | None
    enabled: bool


class RegistrySettingsView(Contract):
    prompt: str
    skills: tuple[RegistrySkillView, ...]
    cliOrder: tuple[str, ...]
    modelTier: str
    tokenLimit: int | None
    minutes: float


class RegistryLimitsView(Contract):
    requestTokenLimit: int | None
    promptCharacters: int
    minutesMin: int
    minutesMax: int
    clis: tuple[str, ...]


class RegistryReadOnlyView(Contract):
    write: str
    writeMode: str
    network: str
    sandbox: bool
    tools: tuple[str, ...]
    commands: str
    requiredInputs: tuple[str, ...]
    optionalInputs: tuple[str, ...]
    outputs: tuple[dict[str, Any], ...]


class RegistryStageView(Contract):
    id: str
    label: str
    kind: str
    role: str
    editable: bool
    readOnly: RegistryReadOnlyView
    settings: RegistrySettingsView | None
    limits: RegistryLimitsView | None
    versionNumber: int | None
    contentMissing: bool


class RegistryView(Contract):
    agentVersionState: AgentVersionState | None
    version: str
    installedVersion: str | None
    active: bool
    baseChanged: bool
    pointerRevision: int
    stages: tuple[RegistryStageView, ...]


def _settings(loaded: LoadedVersion, key: str) -> RegistrySettingsView:
    stage = loaded.registry.stages[key]
    assert stage.budget is not None and loaded.registry.route_rules is not None
    route = loaded.registry.route_rules.roles[stage.role]
    return RegistrySettingsView(
        prompt=loaded.config.prompts[key],
        skills=tuple(
            RegistrySkillView(
                id=s.id, summary=s.summary, available=s.available, reason=s.reason, enabled=key in s.stages
            )
            for s in loaded.config.skills
        ),
        cliOrder=route.cli,
        modelTier=route.tier,
        tokenLimit=stage.budget.max_tokens,
        minutes=stage.budget.max_minutes,
    )


def _stages(loaded: LoadedVersion, versions: dict[str, int], missing: bool) -> tuple[RegistryStageView, ...]:
    registry = loaded.registry
    result = []
    for key, stage in registry.stages.items():
        profile = loaded.config.profiles[key]
        editable = stage.kind == "llm"
        limits = []
        for workflow in registry.workflows.values():
            members = (
                *workflow.planning,
                *workflow.after_plan,
                *workflow.design.stages,
                *workflow.per_task,
                *workflow.final.stages,
            )
            if key in members and workflow.budget and workflow.budget.max_tokens is not None:
                limits.append(workflow.budget.max_tokens)
        mode = "edit" if stage.write_mode == "isolated_copy" else "read"
        result.append(
            RegistryStageView(
                id=key,
                label=stage.label,
                kind=stage.kind,
                role=stage.role,
                editable=editable,
                readOnly=RegistryReadOnlyView(
                    write=profile.write,
                    writeMode=stage.write_mode,
                    network=profile.network,
                    # Bước dùng model luôn chạy trong container; bước còn lại là code của ứng dụng.
                    sandbox=stage.kind == "llm",
                    tools=profile.tools,
                    commands=profile.commands,
                    requiredInputs=stage.inputs,
                    optionalInputs=stage.optional_inputs,
                    outputs=tuple(x.model_dump(mode="json", by_alias=True) for x in stage.all_outputs),
                ),
                settings=_settings(loaded, key) if editable else None,
                limits=RegistryLimitsView(
                    requestTokenLimit=min(limits) if limits else None,
                    promptCharacters=6000,
                    minutesMin=1,
                    minutesMax=180,
                    clis=tuple(sorted(cli for cli, capability in CERTIFIED if capability == mode)),
                )
                if editable
                else None,
                versionNumber=versions.get(key, 1) if editable else None,
                contentMissing=missing,
            )
        )
    return tuple(result)


@router.get("/api/v1/agent-registry")
def agent_registry(
    http: Request, response: Response, actor: Annotated[Actor, Depends(require_actor)]
) -> RegistryView:
    installed = http.app.state.agent_bundle
    with http.app.state.engine.connect() as conn:
        history = conn.execute(
            select(t.evaluation_version.c.revision, t.evaluation_version.c.subject_version, t.agent_snapshot)
            .select_from(
                t.evaluation_version.outerjoin(
                    t.agent_snapshot, t.evaluation_version.c.snapshot_version == t.agent_snapshot.c.version
                )
            )
            .where(t.evaluation_version.c.scope == pointer.SCOPE)
            .order_by(t.evaluation_version.c.revision)
        ).all()
        state = version_state(conn, installed)
        current = history[-1] if history else None
        # Bản cài lúc duyệt lần đầu là phiên bản 1, dù nó chưa từng có dòng lịch sử nào.
        first = (
            conn.execute(
                select(t.agent_snapshot).where(t.agent_snapshot.c.version == history[0].base_version)
            ).first()
            if history and history[0].version is not None and history[0].base_version != history[0].version
            else None
        )
        row = (
            conn.execute(
                select(t.agent_snapshot).where(
                    t.agent_snapshot.c.version == (current.subject_version if current else installed.version)
                )
            ).first()
            if current or installed
            else None
        )
    if current is None and installed is None:
        raise ApiError(503, "context_config_unavailable", "Context configuration is unavailable")
    try:
        if state not in (None, "ok") and installed is not None:
            loaded = load_installed(installed)
        elif row is not None or current:
            loaded = load(row)
        else:
            assert installed is not None
            loaded = load_installed(installed)
        numbers = {key: 1 for key, stage in loaded.registry.stages.items() if stage.kind == "llm"}
        previous: dict[str, RegistrySettingsView] | None = None
        missing = state not in (None, "ok")
        if first is not None:
            with suppress(AgentVersionError):
                base = load(first)
                previous = {key: _settings(base, key) for key in numbers if key in base.config.prompts}
        for index, item in enumerate(history):
            old = None
            if item.version is not None:
                old = load_for_display(item)
            if old is None:
                missing = True
                if index:
                    numbers = {key: value + 1 for key, value in numbers.items()}
                previous = None
                continue
            values = {key: _settings(old, key) for key in numbers if key in old.config.prompts}
            if previous is not None:
                numbers = {
                    key: value + (previous.get(key) != values.get(key)) for key, value in numbers.items()
                }
            elif index:
                numbers = {key: value + 1 for key, value in numbers.items()}
            previous = values
        revision = current.revision if current else 0
        response.headers["ETag"] = etag_of(OBJECT_ID, revision)
        return RegistryView(
            agentVersionState=state,
            version=current.subject_version if current else loaded.version,
            installedVersion=installed.version if installed else None,
            active=current is not None,
            baseChanged=bool(
                current and installed and row is not None and row.base_version != installed.version
            ),
            pointerRevision=revision,
            stages=_stages(loaded, numbers, missing),
        )
    except AgentVersionError as error:
        raise ApiError(503, error.code, "Agent snapshot is unavailable") from None
