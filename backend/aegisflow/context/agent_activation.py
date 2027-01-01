"""Chuẩn bị ngoài khóa và kiểm điều kiện duyệt Registry."""

import hashlib
from datetime import datetime
from typing import Annotated, Any

from pydantic import Field
from sqlalchemy import Connection, select

from aegisflow.api.agent_drafts import _missing
from aegisflow.api.commands import Conflict
from aegisflow.api.errors import ApiError
from aegisflow.api.paging import decode_cursor, encode_cursor
from aegisflow.ask_manager.reading import hidden_questions
from aegisflow.context import agent_versions as av
from aegisflow.context.agent_bundle import AgentVersionError, Bundle, bundle_settings
from aegisflow.context.agent_proposals import evidence_query
from aegisflow.context.output_schema import NOT_IN_PROMPT
from aegisflow.contracts.base import Contract, Sha256, canonical_json
from aegisflow.db import tables as t
from aegisflow.evaluation.subject import installed_subject
from aegisflow.execution import claude_build


def prepare(row: Any, installed: Bundle) -> str | None:
    try:
        loaded = av.load(row)
        bundle = Bundle.model_validate(row.content)
        current = av.cached(installed.version) or av.materialize(installed)
        compiler = installed.subject.compiler
        if bundle.library_policy is not None:
            compiler = installed_subject(
                current.config,
                bundle_settings(installed, current.root),
                executables=tuple(sorted(f.path for f in installed.files if f.executable)),
                library_policy=bundle.library_policy,
            ).compiler
        if bundle.subject.compiler != compiler:
            return "snapshot_incompatible"
        if (
            loaded.config.profiles != current.config.profiles
            or loaded.config.scripts != current.config.scripts
            or loaded.config.knowledge != current.config.knowledge
            or loaded.registry.workflows != current.registry.workflows
            or set(loaded.registry.stages) != set(current.registry.stages)
            or any(
                stage.model_dump(exclude={"budget", "cli", "model_tier"})
                != current.registry.stages[key].model_dump(exclude={"budget", "cli", "model_tier"})
                for key, stage in loaded.registry.stages.items()
            )
        ):
            return "snapshot_incompatible"
        for stage in loaded.registry.stages.values():
            if stage.kind != "llm":
                continue
            assert loaded.registry.route_rules is not None
            route = loaded.registry.route_rules.roles[stage.role]
            if any(
                (cli, "edit" if stage.write_mode == "isolated_copy" else "read") not in claude_build.CERTIFIED
                for cli in route.cli
            ):
                return "snapshot_incompatible"
        for key, prompt in loaded.config.prompts.items():
            stage = loaded.registry.stages[key]
            outputs = (o.name for o in stage.all_outputs if o.owner == "llm" and o.name not in NOT_IN_PROMPT)
            if not 1 <= len(prompt) <= 6000 or any(name not in prompt for name in outputs):
                return "check_failed"
            budget = stage.budget
            if (
                budget is None
                or budget.max_tokens is None
                or budget.max_tokens < 1000
                or not 1 <= budget.max_minutes <= 180
            ):
                return "check_failed"
            for workflow in loaded.registry.workflows.values():
                members = (
                    *workflow.planning,
                    *workflow.after_plan,
                    *workflow.design.stages,
                    *workflow.per_task,
                    *workflow.final.stages,
                )
                if (
                    key in members
                    and workflow.budget
                    and workflow.budget.max_tokens is not None
                    and budget.max_tokens > workflow.budget.max_tokens
                ):
                    return "check_failed"
        return None
    except AgentVersionError as error:
        return error.code
    except (ValueError, OSError):
        return "snapshot_invalid"


def sharing(conn: Connection, draft_id: str, actor_id: str, digest: str, share: Any):
    rows = conn.execute(select(t.agent_draft_source).where(t.agent_draft_source.c.draft_id == draft_id)).all()
    sources: dict[str, set[str]] = {}
    for row in rows:
        sources.setdefault(row.project_id, set()).add(row.source_digest)
    members = set(
        conn.scalars(
            select(t.project_member.c.project_id)
            .where(
                t.project_member.c.actor_id == actor_id, t.project_member.c.project_id.in_(sorted(sources))
            )
            .order_by(t.project_member.c.project_id)
            .with_for_update(read=True)
        )
    )
    if members != set(sources):
        raise _missing()
    if not sources:
        return Conflict("share_confirmation_stale") if share is not None else None
    if share is None:
        return Conflict("share_confirmation_required")
    expected = {
        "digest": digest,
        "projects": [
            {"projectId": project, "sourceDigests": sorted(digests)}
            for project, digests in sorted(sources.items())
        ],
    }
    actual = share.model_dump(mode="json")
    actual["projects"] = sorted(
        ({"projectId": p.projectId, "sourceDigests": sorted(p.sourceDigests)} for p in share.projects),
        key=lambda p: p["projectId"],
    )
    if actual != expected:
        return Conflict("share_confirmation_stale")
    valid = conn.execute(
        evidence_query(t.agent_draft_source).where(t.agent_draft_source.c.draft_id == draft_id)
    ).all()
    if len(valid) != len(rows):
        return Conflict("evidence_unavailable")
    ask_ids = tuple(sorted({row.source_id for row in rows if row.kind == "ask"}))
    if ask_ids:
        hidden = hidden_questions(conn, actor_id, ask_ids)
        answers = {
            row.id: row.answer
            for row in conn.execute(
                select(t.ask_question.c.id, t.ask_question.c.answer).where(t.ask_question.c.id.in_(ask_ids))
            )
        }
        for row in rows:
            if row.kind != "ask":
                continue
            if hidden.get(row.source_id, True):
                return Conflict("evidence_unavailable")
            try:
                current_digest = hashlib.sha256(canonical_json(answers[row.source_id])).hexdigest()
            except (KeyError, ValueError, TypeError, UnicodeError):
                return Conflict("evidence_unavailable")
            if current_digest != row.source_digest:
                return Conflict("evidence_unavailable")
    return None


Revision = Annotated[int, Field(strict=True, ge=0)]
Reason = Annotated[
    str, Field(strict=True, min_length=1, max_length=500, pattern=r"^[^\x00]*[^\s\x00][^\x00]*$")
]


class Source(Contract):
    projectId: str
    sourceDigests: tuple[Sha256, ...]


class Share(Contract):
    digest: Sha256
    projects: tuple[Source, ...]


class InstalledBody(Contract):
    reason: Reason
    pointerRevision: Revision
    confirmUnevaluated: bool = Field(default=False, strict=True)
    discardEdits: bool = Field(default=False, strict=True)


class ActivateBody(Contract):
    digest: Sha256
    reason: Reason
    revision: Revision
    pointerRevision: Revision
    confirmUnevaluated: bool = Field(default=False, strict=True)
    share: Share | None = None


class RollbackBody(Contract):
    version: Sha256
    reason: Reason
    pointerRevision: Revision


class HistoryItem(Contract):
    revision: int
    version: str
    action: str
    actorName: str
    reason: str
    time: datetime
    unevaluated: bool | None
    shared: bool
    rollbackAvailable: bool
    libraryVersion: str | None
    libraryRevoked: bool


class HistoryPage(Contract):
    items: tuple[HistoryItem, ...]
    nextCursor: str | None


def history_page(conn: Connection, query: Any, cursor: str | None, limit: int):
    revision = t.evaluation_version.c.revision
    if cursor is not None:
        try:
            value, identifier = decode_cursor(cursor)
            number = int(value)
            if value != identifier or value != str(number) or not 1 <= number < 2**63:
                raise ValueError
        except ValueError:
            raise ApiError(422, "invalid_cursor", "The cursor is not valid") from None
        query = query.where(revision < number)
    rows = conn.execute(query.order_by(revision.desc()).limit(limit + 1)).all()
    following = (
        encode_cursor(str(rows[limit - 1].revision), str(rows[limit - 1].revision))
        if len(rows) > limit
        else None
    )
    return rows[:limit], following
