"""Danh sách skill theo phiên bản agent đang hoạt động."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select

from aegisflow.api.errors import ApiError
from aegisflow.api.security import require_actor, require_project
from aegisflow.api.sessions import Actor
from aegisflow.context.agent_bundle import AgentVersionError, materialize
from aegisflow.context.agent_versions import load
from aegisflow.context.config import Condition, Skill
from aegisflow.context.skills import check_condition, skill_folders, skill_in_project
from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t
from aegisflow.evaluation import pointer

router = APIRouter()


class SkillPageConditionsView(Contract):
    packages: tuple[str, ...]
    files: tuple[str, ...]
    request: tuple[str, ...]
    signals: tuple[str, ...]


class SkillPageUseView(Contract):
    stageId: str
    state: Literal["always", "when", "unused"]
    conditions: SkillPageConditionsView


class SkillProjectFolder(Contract):
    projectId: str
    folder: str


class AegisflowSkillTarget(Contract):
    place: Literal["aegisflow"] = "aegisflow"
    projects: Literal["all"] | tuple[str, ...]


class RepositorySkillTarget(Contract):
    place: Literal["repository"] = "repository"
    projects: tuple[SkillProjectFolder, ...]


class SkillPageSkillView(Contract):
    id: str
    summary: str
    source: Literal["builtin", "root", "repository"]
    available: bool
    requires: tuple[str, ...]
    scope: AegisflowSkillTarget | RepositorySkillTarget
    uses: tuple[SkillPageUseView, ...]


class SkillPageStageView(Contract):
    id: str
    name: str
    usesAi: bool
    skillIds: tuple[str, ...]


class SkillPageStackView(Contract):
    id: str
    skillIds: tuple[str, ...]


class SkillPageProjectSkillView(Contract):
    id: str
    state: Literal["on", "depends", "off"]
    reason: str | None


class SkillPageProjectStageView(Contract):
    stageId: str
    skills: tuple[SkillPageProjectSkillView, ...]


class SkillPageProjectView(Contract):
    id: str
    name: str
    scannedAt: str | None
    stages: tuple[SkillPageProjectStageView, ...]


class SkillPageView(Contract):
    version: str | None
    limit: Literal[6] = 6
    stages: tuple[SkillPageStageView, ...]
    skills: tuple[SkillPageSkillView, ...]
    stacks: tuple[SkillPageStackView, ...]
    project: SkillPageProjectView | None


def _conditions(value: Condition | None) -> SkillPageConditionsView:
    value = value or Condition()
    return SkillPageConditionsView(
        packages=value.deps_any,
        files=value.task_files_any,
        request=value.request_any,
        signals=value.signals_any,
    )


def forecast_skill(
    skill: Skill,
    stage: str,
    project_id: str,
    packages: frozenset[str],
    packages_known: bool | None,
    signals: frozenset[str],
    repo: dict[str, set[str]] | None,
) -> SkillPageProjectSkillView:
    c = skill.when.get(stage)
    if not skill_in_project(skill, project_id):
        return SkillPageProjectSkillView(id=skill.id, state="off", reason="other_project")
    fixed = Condition(
        deps_any=c.deps_any if c and packages_known else (),
        signals_any=c.signals_any if c and repo is not None else (),
    )
    reason = check_condition(fixed, packages, None, frozenset(), signals)
    if reason:
        return SkillPageProjectSkillView(id=skill.id, state="off", reason=reason)
    uncertain = (
        skill.repository is not None
        or not skill.available
        or repo is None
        or bool(repo.get(skill.function))
        or bool(
            c
            and (
                c.task_files_any
                or c.request_any
                or (c.deps_any and not packages_known)
                or (c.signals_any and repo is None)
            )
        )
    )
    return SkillPageProjectSkillView(id=skill.id, state="depends" if uncertain else "on", reason=None)


@router.get("/api/v1/skills")
def skills_view(
    http: Request, actor: Annotated[Actor, Depends(require_actor)], projectId: str | None = None
) -> SkillPageView:
    installed = http.app.state.agent_bundle
    with http.app.state.engine.connect() as conn:
        if projectId is not None:
            require_project(actor, projectId, conn)
        version = pointer.active_version(conn)
        row = (
            conn.execute(select(t.agent_snapshot).where(t.agent_snapshot.c.version == version)).first()
            if version
            else None
        )
        if version is None and installed is None:
            raise ApiError(503, "context_config_unavailable", "Context configuration is unavailable")
        try:
            loaded = load(row) if version else materialize(installed)
        except AgentVersionError as error:
            raise ApiError(503, error.code, "Agent snapshot is unavailable") from None
        project = None
        scan = None
        pack = None
        if projectId is not None:
            project = conn.execute(select(t.project).where(t.project.c.id == projectId)).one()
            scan = conn.execute(
                select(t.project_library_scan).where(t.project_library_scan.c.project_id == projectId)
            ).first()
            pack = conn.execute(
                select(t.artifact.c.content)
                .where(
                    t.artifact.c.project_id == projectId,
                    t.artifact.c.kind == "context_pack",
                    t.artifact.c.content.is_not(None),
                )
                .order_by(t.artifact.c.created_at.desc(), t.artifact.c.id.desc())
                .limit(1)
            ).scalar()
    registry = loaded.registry.stages
    config = loaded.config.skills
    stages = tuple(
        SkillPageStageView(
            id=k, name=v.label, usesAi=v.kind == "llm", skillIds=tuple(s.id for s in config if k in s.stages)
        )
        for k, v in registry.items()
    )
    skills = tuple(
        SkillPageSkillView(
            id=s.id,
            summary=s.summary,
            source="builtin" if s.source.root == "builtin" else "root",
            available=s.available,
            requires=s.requires,
            scope=(
                RepositorySkillTarget(
                    projects=tuple(SkillProjectFolder(projectId=k, folder=v) for k, v in s.repository.items())
                )
                if s.repository is not None
                else AegisflowSkillTarget(projects=s.projects if s.projects is not None else "all")
            ),
            uses=tuple(
                SkillPageUseView(
                    stageId=k,
                    state="unused"
                    if v.kind != "llm"
                    else "when"
                    if s.when.get(k) and any(s.when[k].model_dump().values())
                    else "always",
                    conditions=_conditions(s.when.get(k)),
                )
                for k, v in registry.items()
                if k in s.stages
            ),
        )
        for s in config
    )
    stacks = (
        tuple(
            SkillPageStackView(
                id=stack.metadata.id,
                skillIds=tuple(
                    s.id
                    for s in config
                    if any(
                        set(c.deps_any).intersection(stack.metadata.detect_packages) for c in s.when.values()
                    )
                ),
            )
            for stack in loaded.library.stacks
        )
        if loaded.library
        else ()
    )
    result_project = None
    if project is not None:
        proposal = scan.proposal if scan and scan.proposal is not None else None
        packages_known = proposal is not None and "packages" in proposal
        packages = (
            frozenset(
                x["name"]
                for x in proposal.get("packages", ())
                if isinstance(x, dict) and isinstance(x.get("name"), str)
            )
            if proposal is not None
            else frozenset()
        )
        signals = (
            frozenset(
                x.get("source", "").rsplit("/", 1)[-1] for x in pack.get("stack", {}).get("signals", ())
            )
            if isinstance(pack, dict)
            else frozenset()
        )
        # Context pack chỉ xác nhận có thư mục, không xác nhận skill hợp lệ.
        repo: dict[str, set[str]] = {}
        if isinstance(pack, dict):
            paths = tuple(path for path in pack.get("tree", ()) if isinstance(path, str))
            for folder, skill_id in skill_folders(paths):
                repo.setdefault(skill_id, set()).add(folder)

        def status(s: Skill, k: str) -> SkillPageProjectSkillView:
            assert projectId is not None
            return forecast_skill(
                s, k, projectId, packages, packages_known, signals, repo if isinstance(pack, dict) else None
            )

        def stage_skills(k, uses_ai):
            members = {s.id: s for s in config if k in s.stages}
            if not uses_ai:
                return tuple(
                    SkillPageProjectSkillView(id=s.id, state="off", reason="unused") for s in members.values()
                )
            states = {s.id: status(s, k) for s in members.values()}
            rank = {"off": 0, "depends": 1, "on": 2}
            pending = list(members)
            while pending:
                current = pending.pop()
                for dependency in members[current].requires:
                    if (
                        dependency in states
                        and states[dependency].reason not in {"other_project", "not_in_repository"}
                        and rank[states[dependency].state] < rank[states[current].state]
                    ):
                        states[dependency] = SkillPageProjectSkillView(
                            id=dependency, state=states[current].state, reason=None
                        )
                        pending.append(dependency)
            return tuple(states.values())

        result_project = SkillPageProjectView(
            id=project.id,
            name=project.name,
            scannedAt=scan.scanned_at.isoformat() if scan is not None and proposal is not None else None,
            stages=tuple(
                SkillPageProjectStageView(stageId=k, skills=stage_skills(k, v.kind == "llm"))
                for k, v in registry.items()
            ),
        )
    return SkillPageView(
        version=loaded.version, stages=stages, skills=skills, stacks=stacks, project=result_project
    )
