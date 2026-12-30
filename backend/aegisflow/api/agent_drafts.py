"""Nháp Registry và quyền đọc theo nguồn hiện tại."""

import uuid
from difflib import unified_diff
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import ValidationError
from sqlalchemy import Connection, case, insert, select, text, update

from aegisflow.api.agent_registry import _settings
from aegisflow.api.budget_policy import _context
from aegisflow.api.commands import (
    CommandContext,
    Conflict,
    Recorded,
    Stale,
    _fingerprint,
    check_version,
    run_command,
)
from aegisflow.api.errors import ApiError
from aegisflow.api.paging import page
from aegisflow.api.secret_filter import find_secrets
from aegisflow.api.security import require_actor, writer
from aegisflow.api.sessions import Actor
from aegisflow.context import agent_checks
from aegisflow.context.agent_bundle import AgentVersionError, Bundle, content_digest
from aegisflow.context.agent_versions import Changes, effective, load, save
from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.library import loader
from aegisflow.library import registry as library_registry

router = APIRouter(prefix="/api/v1/agent-drafts")


class CreateBody(Contract):
    stageId: str
    changes: Changes


class EditBody(Contract):
    changes: Changes
    revision: int


class RevisionBody(Contract):
    revision: int


class DraftSource(Contract):
    projectId: str
    projectName: str
    sourceDigests: tuple[str, ...]


class AgentDraftView(Contract):
    id: str
    stageId: str | None
    state: str
    revision: int
    etag: str
    base: str
    baseEffective: bool
    changes: Changes
    checkedDigest: str | None
    checkResult: dict[str, Any] | None
    sources: tuple[DraftSource, ...]
    diff: dict[str, Any] | None  # null: không đọc được bản gốc của nháp


class AgentDraftPage(Contract):
    items: tuple[AgentDraftView, ...]
    nextCursor: str | None


def _missing() -> ApiError:
    return ApiError(404, "not_found", "Not found")


def _visible(actor: Actor):
    source = t.agent_draft_source
    member = t.project_member
    return (
        ~select(source.c.draft_id)
        .where(
            source.c.draft_id == t.agent_draft.c.id,
            ~select(member.c.project_id)
            .where(member.c.project_id == source.c.project_id, member.c.actor_id == actor.id)
            .exists(),
        )
        .exists()
    )


def _owner(actor: Actor) -> None:
    if actor.kind != "owner":
        raise _missing()


def _installed(http: Request):
    bundle = http.app.state.agent_bundle
    if bundle is None:
        raise ApiError(503, "context_config_unavailable", "Context configuration is unavailable")
    return bundle


def _etag(row: Any) -> str:
    return etag_of(f"agent-draft:{row.id}", row.revision)


def _diff(changes: Changes, snapshot: Any, releases: dict[str, tuple[str, int]]) -> dict[str, Any] | None:
    try:
        loaded = load(snapshot)
    except AgentVersionError:
        return None  # một bản gốc hỏng không làm mất cả danh sách
    diff: dict[str, Any] = {}
    if changes.added_skills:
        diff["added_skills"] = {
            key: {"old": None, "new": item.model_dump(mode="json")}
            for key, item in changes.added_skills.items()
        }
    if changes.library:
        change = changes.library["global"]
        stage_kinds = {item.stage_id: item.kinds for item in library_registry.default_stages()}

        def metadata(digest: str, cases: Any, stages: Any, count: int | None = None) -> dict[str, Any]:
            release = releases.get(digest)
            return {
                "digest": digest,
                "version": release[0] if release else None,
                "stacks": release[1] if release else count,
                "cases_stacks": list(cases),
                "stages": [
                    item.model_dump(mode="json")
                    | {"kinds": list(getattr(item, "kinds", stage_kinds.get(item.stage_id, ())))}
                    for item in stages
                ],
            }

        policy = loaded.library_policy
        old = None
        if policy:
            old = metadata(
                policy.library_digest,
                policy.cases_stacks,
                policy.stages,
                len(loaded.library.stacks) if loaded.library else None,
            )
        try:
            stages = library_registry.policy_for(change).stages
        except loader.LibraryError:
            stages = change.stages
        diff["library"] = {
            "global": {"old": old, "new": metadata(change.library_digest, change.cases_stacks, stages)}
        }
    for field, values in changes.model_dump(mode="json").items():
        if field in ("library", "added_skills"):
            continue
        for key, value in values.items():
            stage_key = (
                key
                if key in loaded.registry.stages
                else next(
                    (k for k, s in loaded.registry.stages.items() if s.role == key and s.kind == "llm"), None
                )
            )
            if stage_key is None or stage_key not in loaded.config.prompts:
                continue
            old_settings = _settings(loaded, stage_key)
            old = {
                "prompts": old_settings.prompt,
                "skills": [s.id for s in old_settings.skills if s.enabled],
                "cli_order": list(old_settings.cliOrder),
                "model_tier": old_settings.modelTier,
                "token_limit": old_settings.tokenLimit,
                "minutes": old_settings.minutes,
            }[field]
            entry: dict[str, Any] = {"old": old, "new": value}
            if field == "prompts":
                entry["unified"] = "".join(
                    unified_diff(
                        old.splitlines(keepends=True),
                        value.splitlines(keepends=True),
                        fromfile="old",
                        tofile="new",
                    )
                )
            diff.setdefault(field, {})[key] = entry
    return diff


def _view(
    row: Any,
    current: str,
    snapshot: Any,
    sources: tuple[dict[str, Any], ...],
    releases: dict[str, tuple[str, int]],
) -> dict[str, Any]:
    stored = row.changes
    changes = Changes.model_validate(stored.get("data", stored))
    return {
        "id": row.id,
        "stageId": stored.get("stageId"),
        "state": row.state,
        "revision": row.revision,
        "etag": _etag(row),
        "base": row.base_version,
        "baseEffective": row.base_version == current,
        "changes": changes.model_dump(mode="json"),
        "checkedDigest": row.checked_digest,
        "checkResult": row.check_result,
        "diff": _diff(changes, snapshot, releases),
        "sources": sources,
    }


def _sources(conn: Connection, ids: list[str]) -> dict[str, tuple[dict[str, Any], ...]]:
    rows = conn.execute(
        select(t.agent_draft_source, t.project.c.name)
        .join(t.project, t.project.c.id == t.agent_draft_source.c.project_id)
        .where(t.agent_draft_source.c.draft_id.in_(ids))
    ).all()
    grouped: dict[str, dict[str, dict[str, Any]]] = {}
    for row in rows:
        project = grouped.setdefault(row.draft_id, {}).setdefault(
            row.project_id, {"projectId": row.project_id, "projectName": row.name, "sourceDigests": set()}
        )
        project["sourceDigests"].add(row.source_digest)
    return {
        draft: tuple(
            {**project, "sourceDigests": sorted(project["sourceDigests"])}
            for _, project in sorted(projects.items())
        )
        for draft, projects in grouped.items()
    }


def _releases(conn: Connection, rows: Any) -> dict[str, tuple[str, int]]:
    digests: set[str] = set()
    for row in rows:
        changes = Changes.model_validate(row.changes.get("data", row.changes))
        if changes.library:
            digests.add(changes.library["global"].library_digest)
            policy = row.content.get("library_policy")
            if policy:
                digests.add(policy["library_digest"])
    if not digests:
        return {}
    releases = conn.execute(
        select(t.library_release.c.digest, t.library_release.c.version, t.library_release.c.content).where(
            t.library_release.c.digest.in_(digests)
        )
    )
    return {
        row.digest: (
            row.version,
            len(
                {
                    path.split("/")[1]
                    for path in row.content["files"]
                    if path.startswith("stacks/") and len(path.split("/")) > 2
                }
            ),
        )
        for row in releases
    }


@router.get("", response_model=AgentDraftPage)
def list_drafts(
    http: Request,
    actor: Annotated[Actor, Depends(require_actor)],
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, Any]:
    _owner(actor)
    installed = _installed(http)
    with http.app.state.engine.connect() as conn:
        current = effective(conn, installed)
        query = (
            select(t.agent_draft, t.agent_snapshot)
            .join(t.agent_snapshot, t.agent_snapshot.c.version == t.agent_draft.c.base_version)
            .where(_visible(actor))
        )
        rows, following = page(
            conn, query, t.agent_draft.c.created_at, t.agent_draft.c.id, cursor=cursor, limit=limit
        )
        sources = _sources(conn, [row.id for row in rows])
        releases = _releases(conn, rows)
    return {
        "items": tuple(_view(row, current, row, sources.get(row.id, ()), releases) for row in rows),
        "nextCursor": following,
    }


@router.get("/{draft_id}", response_model=AgentDraftView)
def get_draft(
    draft_id: str, http: Request, response: Response, actor: Annotated[Actor, Depends(require_actor)]
) -> dict[str, Any]:
    _owner(actor)
    installed = _installed(http)
    with http.app.state.engine.connect() as conn:
        current = effective(conn, installed)
        row = conn.execute(
            select(t.agent_draft, t.agent_snapshot)
            .join(t.agent_snapshot, t.agent_snapshot.c.version == t.agent_draft.c.base_version)
            .where(t.agent_draft.c.id == draft_id, _visible(actor))
        ).first()
        sources = _sources(conn, [draft_id]) if row is not None else {}
        releases = _releases(conn, [row]) if row is not None else {}
    if row is None:
        raise _missing()
    response.headers["ETag"] = _etag(row)
    return _view(row, current, row, sources.get(row.id, ()), releases)


def _validate_target(http: Request, stage_id: str, changes: Changes) -> None:
    stage = http.app.state.registry.stages.get(stage_id)
    if stage is None or stage.kind != "llm":
        raise _missing()
    if changes.library and (stage_id != "plan" or changes.model_fields_set - {"library"}):
        raise ApiError(422, "invalid_request", "The request is not valid")
    for field in (changes.prompts, changes.skills, changes.token_limit, changes.minutes):
        if any(key != stage_id for key in field):
            raise ApiError(422, "invalid_request", "The request is not valid")
    for field in (changes.cli_order, changes.model_tier):
        if any(key != stage.role for key in field):
            raise ApiError(422, "invalid_request", "The request is not valid")


def _affected(http: Request, stage_id: str | None, changes: Changes) -> set[str]:
    result = {stage_id} if stage_id else set()
    for field in (changes.prompts, changes.skills, changes.token_limit, changes.minutes):
        result.update(field)
    for item in changes.added_skills.values():
        result.update(item.stages)
    roles = set(changes.cli_order) | set(changes.model_tier)
    result.update(
        key
        for key, stage in http.app.state.registry.stages.items()
        if stage.kind == "llm" and stage.role in roles
    )
    return result


def _conflicts(
    conn: Connection, http: Request, stage_id: str | None, changes: Changes, exclude: str | None = None
) -> bool:
    wanted = _affected(http, stage_id, changes)
    rows = conn.execute(
        select(t.agent_draft.c.id, t.agent_draft.c.changes).where(
            t.agent_draft.c.state.in_(("open", "checked"))
        )
    ).all()
    for row in rows:
        if row.id == exclude:
            continue
        data = row.changes
        other = Changes.model_validate(data.get("data", data))
        if (
            changes.library
            or other.library
            or set(changes.added_skills) & set(other.added_skills)
            or wanted & _affected(http, data.get("stageId"), other)
        ):
            return True
    return False


def create_in_transaction(
    conn: Connection,
    http: Request,
    actor: Actor,
    stage_id: str,
    changes: Changes,
    base_version: str,
    sources: tuple[Any, ...] = (),
) -> str | Conflict:
    """Dùng chung đường nhận nháp; nguồn chỉ do server cung cấp."""
    _validate_target(http, stage_id, changes)
    if changes.added_skills:
        from aegisflow.api.blobs import BlobStore, lock_blobs

        lock_blobs(conn, shared=True)
        blobs = BlobStore(http.app.state.settings.data_dir)
        if not all(blobs.verify(item.archive_digest) for item in changes.added_skills.values()):
            return Conflict("not_found")
    if _conflicts(conn, http, stage_id, changes):
        return Conflict("draft_exists")
    identifier = uuid.uuid4().hex
    conn.execute(
        insert(t.agent_draft).values(
            id=identifier,
            base_version=base_version,
            changes={"stageId": stage_id, "data": changes.model_dump(mode="json")},
            state="open",
            author_id=actor.id,
        )
    )
    if sources:
        conn.execute(
            insert(t.agent_draft_source),
            [
                {
                    "draft_id": identifier,
                    "project_id": source.project_id,
                    "kind": source.kind,
                    "source_id": source.source_id,
                    "source_digest": source.source_digest,
                }
                for source in sources
            ],
        )
    return identifier


def _replay(
    conn: Connection, actor: Actor, key: str, fingerprint: str, draft_id: str | None
) -> Recorded | Conflict | None:
    # shortcut: tìm trong nhật ký của một actor, chưa có index theo khóa; thêm khi nhật ký lớn.
    detail = conn.scalar(
        select(t.audit_log.c.detail).where(
            t.audit_log.c.actor_id == actor.id,
            t.audit_log.c.action == "agent_draft.command",
            t.audit_log.c.detail["key"].astext == key,
        )
    )
    if detail is None:
        return None
    for identifier in {detail["id"], draft_id} - {None}:
        if not conn.scalar(
            select(t.agent_draft.c.id).where(t.agent_draft.c.id == identifier, _visible(actor))
        ):
            raise _missing()
    if detail["fingerprint"] != fingerprint:
        return Conflict("idempotency_conflict")
    return Recorded({"id": detail["id"], "revision": detail["revision"]})


def _command(
    action: str, draft_id: str | None, body: CreateBody | EditBody | RevisionBody, http: Request, actor: Actor
) -> Response:
    _owner(actor)
    if isinstance(body, CreateBody | EditBody):
        try:
            found = any(find_secrets(prompt.encode("utf-8")) for prompt in body.changes.prompts.values())
        except UnicodeEncodeError:
            raise ApiError(422, "invalid_request", "The request is not valid") from None
        if found:
            raise ApiError(422, "prompt_secret", "The prompt looks like it contains a secret")
    ctx = _context(None, http, actor)
    installed = _installed(http)
    resource = draft_id or "new"
    fingerprint = _fingerprint(f"{action}:{resource}", body, ctx.if_match)

    def replay(conn: Connection):
        return _replay(conn, actor, ctx.idempotency_key, fingerprint, draft_id)

    def handle(conn: Connection):
        conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": 485901231})
        if action == "create":
            assert isinstance(body, CreateBody)
            stage = http.app.state.registry.stages.get(body.stageId)
            if stage is not None and stage.kind != "llm":
                stage = None
            if stage is None:
                raise _missing()
            created = create_in_transaction(
                conn, http, actor, body.stageId, body.changes, effective(conn, installed)
            )
            if isinstance(created, Conflict):
                return created
            identifier, revision = created, 1
        else:
            row = conn.execute(
                select(t.agent_draft).where(t.agent_draft.c.id == draft_id, _visible(actor)).with_for_update()
            ).first()
            if row is None:
                raise _missing()
            assert isinstance(body, EditBody | RevisionBody)
            problem = check_version(
                f"agent-draft:{row.id}", row.revision, if_match=ctx.if_match, seen_revision=body.revision
            )
            if problem is not None:
                return problem
            if row.state not in ("open", "checked"):
                return Conflict("draft_closed")
            values: dict[str, Any] = {
                "revision": row.revision + 1,
                "state": "discarded" if action == "discard" else "open",
                "checked_digest": None,
                "check_result": None,
                "updated_at": text("now()"),
            }
            if action == "edit":
                assert isinstance(body, EditBody)
                _validate_target(http, row.changes.get("stageId", ""), body.changes)
                if body.changes.added_skills:
                    from aegisflow.api.blobs import BlobStore, lock_blobs

                    lock_blobs(conn, shared=True)
                    blobs = BlobStore(http.app.state.settings.data_dir)
                    if not all(
                        blobs.verify(item.archive_digest) for item in body.changes.added_skills.values()
                    ):
                        return Conflict("not_found")
                if _conflicts(conn, http, row.changes.get("stageId"), body.changes, row.id):
                    return Conflict("draft_exists")
                values["changes"] = {
                    "stageId": row.changes.get("stageId"),
                    "data": body.changes.model_dump(mode="json"),
                }
            if action == "rebase":
                values["base_version"] = effective(conn, installed)
            conn.execute(update(t.agent_draft).where(t.agent_draft.c.id == row.id).values(**values))
            if action == "discard":
                conn.execute(
                    update(t.agent_proposal)
                    .where(t.agent_proposal.c.draft_id == row.id, t.agent_proposal.c.state == "drafted")
                    .values(
                        state=case(
                            (t.agent_proposal.c.subject_version == effective(conn, installed), "open"),
                            else_="stale",
                        ),
                        draft_id=None,
                        revision=t.agent_proposal.c.revision + 1,
                        updated_at=text("now()"),
                    )
                )
            identifier, revision = row.id, row.revision + 1
        conn.execute(
            insert(t.audit_log).values(
                actor_id=actor.id,
                action="agent_draft.command",
                detail={
                    "id": identifier,
                    "revision": revision,
                    "key": ctx.idempotency_key,
                    "fingerprint": fingerprint,
                    "action": action,
                },
            )
        )
        return Recorded({"id": identifier, "revision": revision})

    return run_command(ctx, "agent-draft", resource, body, handle, replay=replay)


@router.post("")
def create(body: CreateBody, http: Request, actor: Annotated[Actor, Depends(writer)]) -> Response:
    return _command("create", None, body, http, actor)


@router.post("/{draft_id}")
def edit(draft_id: str, body: EditBody, http: Request, actor: Annotated[Actor, Depends(writer)]) -> Response:
    return _command("edit", draft_id, body, http, actor)


@router.post("/{draft_id}/discard")
def discard(
    draft_id: str, body: RevisionBody, http: Request, actor: Annotated[Actor, Depends(writer)]
) -> Response:
    return _command("discard", draft_id, body, http, actor)


@router.post("/{draft_id}/rebase")
def rebase(
    draft_id: str, body: RevisionBody, http: Request, actor: Annotated[Actor, Depends(writer)]
) -> Response:
    return _command("rebase", draft_id, body, http, actor)


@router.post("/{draft_id}/check")
def check_draft(
    draft_id: str, body: RevisionBody, http: Request, actor: Annotated[Actor, Depends(writer)]
) -> Response:
    return check_in_registry(draft_id, body, http, actor)


def check_in_registry(
    draft_id: str, body: RevisionBody, http: Request, actor: Actor, *, context: CommandContext | None = None
) -> Response:
    _owner(actor)
    ctx = context or _context(None, http, actor)
    installed = _installed(http)
    with ctx.engine.connect() as conn:
        row = conn.execute(
            select(t.agent_draft).where(t.agent_draft.c.id == draft_id, _visible(actor))
        ).first()
        if row is None:
            raise _missing()
        snapshot = conn.execute(
            select(t.agent_snapshot).where(t.agent_snapshot.c.version == row.base_version)
        ).first()
        current = effective(conn, installed)
    if snapshot is None:
        raise ApiError(503, "snapshot_missing", "Agent snapshot is unavailable")
    try:
        load(snapshot)
    except AgentVersionError as error:
        raise ApiError(503, error.code, "Agent snapshot is unavailable") from None
    bundle = Bundle.model_validate(snapshot.content)
    # Các trường khác có thể đang sai; phần kiểm tra báo từng lỗi, nên ở đây chỉ đọc phần thư viện.
    wanted = row.changes["data"].get("library")
    change = candidate = library_error = None
    if wanted:
        try:
            change = Changes(library=wanted).library["global"]
            with ctx.engine.connect() as conn:
                candidate = library_registry.candidate(conn, change)
        except ValidationError:
            library_error = "invalid"
        except loader.LibraryError as error:
            library_error = (
                error.code
                if error.code
                in ("missing", "library_revoked", "unknown_stack", "cases_not_proven", "invalid")
                else "invalid"
            )
    added = {}
    added_error = None
    try:
        from aegisflow.api.blobs import BlobStore
        from aegisflow.skills_import.archive import read_archive

        changes = Changes.model_validate(row.changes["data"])
        blobs = BlobStore(http.app.state.settings.data_dir)
        added = {key: read_archive(blobs, item.archive_digest) for key, item in changes.added_skills.items()}
    except AgentVersionError as error:
        added_error = error.code
    except ValidationError:
        added_error = "snapshot_invalid"
    results, built = agent_checks.check(
        bundle,
        row.changes["stageId"],
        row.changes["data"],
        row.base_version == current,
        library=candidate,
        library_error=library_error,
        added=added,
        added_error=added_error,
    )
    fingerprint = _fingerprint(f"check:{draft_id}", body, ctx.if_match)

    def replay(conn: Connection):
        return _replay(conn, actor, ctx.idempotency_key, fingerprint, draft_id)

    def handle(conn: Connection):
        if candidate is not None and change is not None:
            try:
                library_registry.present(conn, change.library_digest, candidate.revision)
            except loader.LibraryError as error:
                item = next(item for item in results if item["code"] == "library_available")
                item.update(passed=False, errorCode=error.code)
        locked = conn.execute(
            select(t.agent_draft).where(t.agent_draft.c.id == draft_id, _visible(actor)).with_for_update()
        ).first()
        if locked is None:
            raise _missing()
        problem = check_version(
            f"agent-draft:{locked.id}", locked.revision, if_match=ctx.if_match, seen_revision=body.revision
        )
        if problem is not None:
            return problem
        if locked.revision != row.revision:
            return Stale(locked.revision)
        if locked.state not in ("open", "checked"):
            return Conflict("draft_closed")
        if effective(conn, installed) != row.base_version:
            next(item for item in results if item["code"] == "base_current")["passed"] = False
        passed = all(item["passed"] for item in results)
        digest = content_digest(row.changes)
        if passed and built is not None:
            digest = save(conn, built, "edited", row.base_version, validated=True)
        revision = locked.revision + 1
        conn.execute(
            update(t.agent_draft)
            .where(t.agent_draft.c.id == draft_id)
            .values(
                revision=revision,
                state="checked" if passed else "open",
                checked_digest=digest,
                check_result={"passed": passed, "checks": results},
                updated_at=text("now()"),
            )
        )
        conn.execute(
            insert(t.audit_log).values(
                actor_id=actor.id,
                action="agent_draft.command",
                detail={
                    "id": draft_id,
                    "revision": revision,
                    "key": ctx.idempotency_key,
                    "fingerprint": fingerprint,
                    "action": "check",
                },
            )
        )
        return Recorded({"id": draft_id, "revision": revision})

    return run_command(ctx, "agent-draft", draft_id, body, handle, replay=replay)
