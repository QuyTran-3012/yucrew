"""Tìm skill cho chủ cài đặt."""

import hashlib
import re
from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import Field
from sqlalchemy import func, insert, select, text, update
from starlette.responses import JSONResponse

from aegisflow.api.commands import lock_key
from aegisflow.api.errors import ApiError
from aegisflow.api.security import require_actor, require_project, writer
from aegisflow.api.sessions import Actor
from aegisflow.api.skills_view import AegisflowSkillTarget, RepositorySkillTarget
from aegisflow.context.projection import mask_secrets
from aegisflow.context.skills import skill_folders
from aegisflow.contracts.base import Contract, canonical_json
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.skills_import import store
from aegisflow.skills_import.community import CommunityPost
from aegisflow.skills_import.links import ImportFailure, parse_link
from aegisflow.skills_import.preview import SkillImportPreview, preview

router = APIRouter()
BASE = "/api/v1/skills/searches"


def owner(actor: Annotated[Actor, Depends(require_actor)]) -> Actor:
    if actor.kind != "owner":
        raise ApiError(403, "owner_required", "Only the owner can do this")
    return actor


Owner = Annotated[Actor, Depends(owner)]


def write_owner(actor: Annotated[Actor, Depends(writer)]) -> Actor:
    return owner(actor)


WriteOwner = Annotated[Actor, Depends(write_owner)]


class SkillSearchLink(Contract):
    kind: Literal["link"]
    url: Annotated[str, Field(min_length=1, max_length=2048)]


class SkillSearchNeed(Contract):
    kind: Literal["need"]
    text: Annotated[str, Field(min_length=1, max_length=300)]


class SkillSearchSource(Contract):
    url: str
    owner: str
    repo: str
    path: str
    commit: str
    official: bool


class SkillSearchCandidate(Contract):
    id: str
    kind: Literal["skill", "plugin", "mcp"]
    name: str
    summary: str
    source: SkillSearchSource
    stars: int | None
    license: str | None
    updatedAt: str | None
    bytes: int
    recommended: bool


class SkillSearchFinding(Contract):
    code: Literal[
        "script", "network", "secret", "odd_command", "hidden_text", "too_large", "no_license", "binary"
    ]
    severity: Literal["info", "warning", "danger"]
    file: str | None
    line: int | None


class SkillSearchCondition(Contract):
    kind: Literal["always", "request_type", "package", "file"]
    values: tuple[str, ...]


class SkillSearchOverlap(Contract):
    skill: str
    relation: Literal["same", "overlap", "conflict"]
    note: str


class SkillSearchPart(Contract):
    kind: Literal["skill", "hook", "command", "mcp"]
    name: str
    used: bool


class SkillSearchTicket(Contract):
    candidateId: str
    kind: Literal["skill", "plugin", "mcp"]
    verdict: Literal["use", "maybe", "avoid"]
    reason: str
    stages: tuple[str, ...]
    outsideStages: str | None
    when: tuple[SkillSearchCondition, ...]
    overlaps: tuple[SkillSearchOverlap, ...]
    findings: tuple[SkillSearchFinding, ...]
    dangerous: bool
    parts: tuple[SkillSearchPart, ...]


class SkillSearchAccount(Contract):
    label: str
    model: str


class SkillSearchDelivery(Contract):
    projectId: str
    url: str | None
    state: Literal["queued", "open", "failed"]
    code: str | None


class SkillSearchCommunity(Contract):
    state: Literal["idle", "running", "ready", "failed"]
    code: str | None
    items: tuple[CommunityPost, ...]


class SkillSearchView(Contract):
    id: str
    input: SkillSearchLink | SkillSearchNeed
    state: Literal["queued", "fetching", "reading", "ready", "failed", "cancelled"]
    code: str | None
    createdAt: datetime
    candidates: tuple[SkillSearchCandidate, ...]
    ticket: SkillSearchTicket | None
    account: SkillSearchAccount | None
    revision: int
    etag: str
    deliveries: tuple[SkillSearchDelivery, ...] | None = None
    community: SkillSearchCommunity


class SkillSearchList(Contract):
    items: tuple[SkillSearchView, ...]


class SkillSearchCreated(Contract):
    searchId: str


class SkillFolder(Contract):
    path: str
    label: str


class SkillFolders(Contract):
    folders: tuple[SkillFolder, ...]


def _view(row):
    candidates = tuple(
        SkillSearchCandidate.model_validate(
            {k: v for k, v in c.items() if k not in {"digest", "findings", "parts", "proposal"}}
        )
        for c in row["candidates"]
    )
    account = (
        SkillSearchAccount(label=row["account_label"], model=row["model"])
        if row["account_label"] is not None and row["model"] is not None
        else None
    )
    return SkillSearchView(
        id=row["id"],
        input=row["input"],
        state=row["state"],
        code=row["code"],
        createdAt=row["created_at"],
        candidates=candidates,
        ticket=row["ticket"],
        account=account,
        revision=row["revision"],
        etag=row["etag"],
        community=SkillSearchCommunity.model_validate(row["community"]),
        deliveries=(
            tuple(
                SkillSearchDelivery.model_validate(
                    {key: item[key] for key in ("projectId", "url", "state", "code")}
                )
                for item in row["deliveries"]
            )
            if row["deliveries"] is not None
            else None
        ),
    )


@router.get(BASE)
def list_searches(
    http: Request, actor: Owner, limit: Annotated[int, Query(ge=1, le=50)] = 10
) -> SkillSearchList:
    with http.app.state.engine.connect() as db:
        return SkillSearchList(items=tuple(_view(row) for row in store.list_searches(db, limit)))


@router.get(BASE + "/{search_id}")
def get_search(search_id: str, http: Request, actor: Owner) -> SkillSearchView:
    with http.app.state.engine.connect() as db:
        row = store.get(db, search_id) if "\x00" not in search_id else None
    if row is None:
        raise ApiError(404, "not_found", "Not found")
    return _view(row)


def _command(http, actor, operation, payload, action):
    key = http.headers.get("idempotency-key", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", key):
        raise ApiError(422, "invalid_idempotency_key", "Idempotency-Key is missing or not valid")
    fingerprint = hashlib.sha256(
        canonical_json([operation, payload, http.headers.get("if-match")])
    ).hexdigest()
    key_hash = hashlib.sha256(key.encode()).hexdigest()
    with http.app.state.engine.begin() as db:
        if not http.app.state.sessions.hold(db, http.state.token):
            raise ApiError(401, "unauthorized", "Sign in to continue")
        db.execute(
            text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock_key(actor.id, "", "skill-search", key)}
        )
        saved = db.scalar(
            select(t.audit_log.c.detail).where(
                t.audit_log.c.actor_id == actor.id,
                t.audit_log.c.action == "skill_search.command",
                t.audit_log.c.detail["key"].astext == key_hash,
            )
        )
        if saved is not None:
            if saved["fingerprint"] != fingerprint:
                raise ApiError(409, "idempotency_conflict", "The command conflicts with an earlier one")
            return saved["value"]
        value = action(db)
        db.execute(
            insert(t.audit_log).values(
                actor_id=actor.id,
                project_id=None,
                action="skill_search.command",
                detail={"key": key_hash, "fingerprint": fingerprint, "value": value},
            )
        )
        return value


@router.post(BASE, response_model=SkillSearchCreated)
def create_search(
    body: SkillSearchLink | SkillSearchNeed, http: Request, actor: WriteOwner
) -> SkillSearchCreated:
    data = body.model_dump()
    if isinstance(body, SkillSearchLink):
        try:
            parse_link(body.url)
        except ImportFailure as exc:
            raise ApiError(422, exc.code, "Link is not supported") from None
    else:
        data["text"] = mask_secrets(body.text.encode()).decode()

    def create(db):
        identity = uuid4().hex
        store.create(db, identity, data, actor.id, datetime.now(UTC))
        return {"searchId": identity}

    return SkillSearchCreated(**_command(http, actor, "create", data, create))


@router.post(BASE + "/{search_id}/cancel", status_code=202)
def cancel_search(search_id: str, http: Request, actor: WriteOwner) -> Response:
    def cancel(db):
        row = (
            db.execute(select(t.skill_search).where(t.skill_search.c.id == search_id).with_for_update())
            .mappings()
            .first()
            if "\x00" not in search_id
            else None
        )
        if row is None:
            raise ApiError(404, "not_found", "Not found")
        match = http.headers.get("if-match")
        if not match:
            raise ApiError(428, "precondition_required", "If-Match is required")
        if match != etag_of(search_id, row["revision"]):
            raise ApiError(412, "stale_revision", "The data has changed")
        if not store.cancel(db, search_id, row["revision"], datetime.now(UTC)):
            raise ApiError(409, "cancelled", "The search cannot be cancelled")
        return {}

    _command(http, actor, "cancel", search_id, cancel)
    return Response(status_code=202)


@router.post(BASE + "/{search_id}/community", status_code=202)
def request_community(search_id: str, http: Request, actor: WriteOwner) -> Response:
    def request(db):
        row = (
            db.execute(select(t.skill_search).where(t.skill_search.c.id == search_id).with_for_update())
            .mappings()
            .first()
            if "\x00" not in search_id
            else None
        )
        if row is None:
            raise ApiError(404, "not_found", "Not found")
        match = http.headers.get("if-match")
        if not match:
            raise ApiError(428, "precondition_required", "If-Match is required")
        if match != etag_of(search_id, row["revision"]):
            raise ApiError(412, "stale_revision", "The data has changed")
        if row["state"] != "ready" or row["ticket"] is None or row["community"]["state"] == "running":
            raise ApiError(409, "stale_revision", "The ticket is not ready")
        db.execute(
            update(t.skill_search)
            .where(t.skill_search.c.id == search_id)
            .values(
                community={"state": "running", "code": None, "items": []},
                community_owner=None,
                community_expires_at=None,
                community_attempts=0,
                revision=t.skill_search.c.revision + 1,
                updated_at=datetime.now(UTC),
            )
        )
        return {}

    _command(http, actor, "community", search_id, request)
    return Response(status_code=202)


@router.post(BASE + "/{search_id}/community/cancel", status_code=202)
def cancel_community(search_id: str, http: Request, actor: WriteOwner) -> Response:
    def cancel(db):
        row = (
            db.execute(select(t.skill_search).where(t.skill_search.c.id == search_id).with_for_update())
            .mappings()
            .first()
            if "\x00" not in search_id
            else None
        )
        if row is None:
            raise ApiError(404, "not_found", "Not found")
        match = http.headers.get("if-match")
        if not match:
            raise ApiError(428, "precondition_required", "If-Match is required")
        if match != etag_of(search_id, row["revision"]):
            raise ApiError(412, "stale_revision", "The data has changed")
        if row["community"]["state"] != "running":
            raise ApiError(409, "stale_revision", "The lookup is not running")
        db.execute(
            update(t.skill_search)
            .where(t.skill_search.c.id == search_id)
            .values(
                community={"state": "idle", "code": None, "items": []},
                community_owner=None,
                community_expires_at=None,
                community_fence=t.skill_search.c.community_fence + 1,
                revision=t.skill_search.c.revision + 1,
                updated_at=datetime.now(UTC),
            )
        )
        return {}

    _command(http, actor, "cancel_community", search_id, cancel)
    return Response(status_code=202)


def _folders(paths: tuple[str, ...]) -> tuple[str, ...]:
    manifests = ("package.json", "pyproject.toml", "Cargo.toml")
    probes = tuple(
        f"{path.rsplit('/', 1)[0]}/.claude/skills/probe/SKILL.md"
        for path in paths
        if "/" in path and path.rsplit("/", 1)[1] in manifests
    )
    return tuple(sorted({""} | {folder for folder, _ in skill_folders(probes, paths)}))


@router.get("/api/v1/skills/folders")
def folders(http: Request, actor: Owner, projectId: str) -> SkillFolders:
    with http.app.state.engine.connect() as db:
        require_project(actor, projectId, db)
        pack = db.scalar(
            select(t.artifact.c.content)
            .where(
                t.artifact.c.project_id == projectId,
                t.artifact.c.kind == "context_pack",
                t.artifact.c.content.is_not(None),
            )
            .order_by(t.artifact.c.created_at.desc(), t.artifact.c.id.desc())
            .limit(1)
        )
    paths = tuple(p for p in pack.get("tree", ()) if isinstance(p, str)) if isinstance(pack, dict) else ()
    return SkillFolders(folders=tuple(SkillFolder(path=p, label=p or "/") for p in _folders(paths)))


class SkillSearchRead(Contract):
    candidateId: str


@router.post(BASE + "/{search_id}/read", status_code=202)
def read_search(search_id: str, body: SkillSearchRead, http: Request, actor: WriteOwner) -> Response:
    from aegisflow.api.blobs import BlobStore

    def read(db):
        row = (
            db.execute(select(t.skill_search).where(t.skill_search.c.id == search_id).with_for_update())
            .mappings()
            .first()
            if "\x00" not in search_id
            else None
        )
        if row is None:
            raise ApiError(404, "not_found", "Not found")
        match = http.headers.get("if-match")
        if not match:
            raise ApiError(428, "precondition_required", "If-Match is required")
        if match != etag_of(search_id, row["revision"]):
            raise ApiError(409, "stale_revision", "The data has changed")
        if row["state"] not in ("ready", "failed"):
            raise ApiError(409, "stale_revision", "The search is not ready")
        candidate = next((c for c in row["candidates"] if c["id"] == body.candidateId), None)
        if candidate is None or not BlobStore(http.app.state.settings.data_dir).verify(candidate["digest"]):
            raise ApiError(404, "not_found", "Not found")
        if not store.request_read(db, search_id, body.candidateId, row["revision"], datetime.now(UTC)):
            raise ApiError(409, "stale_revision", "The data has changed")
        return {}

    _command(http, actor, "read", {"search": search_id, "candidateId": body.candidateId}, read)
    return Response(status_code=202)


class SkillSearchPreview(Contract):
    stages: tuple[str, ...]
    when: tuple[SkillSearchCondition, ...]
    target: AegisflowSkillTarget | RepositorySkillTarget


def _skill_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")[:128].rstrip("-") or "skill"


def _skill_names(candidate, existing, *, rename: bool, reserved: tuple[str, ...] = ()) -> tuple[str, ...]:
    name = _skill_name(candidate["name"])
    if candidate["kind"] != "plugin":
        return (name,)
    result = []
    occupied = {item.id.casefold() for item in existing} | {name.casefold() for name in reserved}
    for part in candidate.get("parts", ()):
        if part.get("kind") != "skill" or part.get("used") is not True:
            continue
        bare = _skill_name(part["name"])
        if rename and bare.casefold() in occupied:
            suffix = bare[:126].rstrip("-")
            prefix = name[: 127 - len(suffix)].rstrip("-")
            chosen = prefix + "-" + suffix
        else:
            chosen = bare
        result.append(chosen)
        occupied.add(chosen.casefold())
    return tuple(result)


def _added_names(loaded) -> tuple[str, ...]:
    root = loaded.root / "skills" / "added"
    return tuple(item.name for item in root.iterdir()) if root.is_dir() else ()


@router.post(BASE + "/{search_id}/preview")
def preview_search(
    search_id: str, body: SkillSearchPreview, http: Request, actor: WriteOwner
) -> SkillImportPreview:
    with http.app.state.engine.connect() as db:
        return _preview_search(db, search_id, body, http, actor)


def _preview_search(
    db, search_id: str, body: SkillSearchPreview, http: Request, actor: Actor
) -> SkillImportPreview:
    from aegisflow.context.agent_bundle import AgentVersionError, materialize
    from aegisflow.context.agent_versions import load
    from aegisflow.context.config import Condition, Skill, SkillSource
    from aegisflow.evaluation import pointer

    row = store.get(db, search_id) if "\x00" not in search_id else None
    if row is None:
        raise ApiError(404, "not_found", "Not found")
    stale = row["state"] != "ready" or row["ticket"] is None
    match = http.headers.get("if-match")
    stale = stale or (match is not None and match != row["etag"])
    ticket = row["ticket"] or {}
    candidate = next((c for c in row["candidates"] if c["id"] == ticket.get("candidateId")), None)
    if candidate is None:
        return SkillImportPreview(perStage=(), blocked=("stale_revision",), pullRequests=0)
    version = pointer.active_version(db)
    snapshot = (
        db.execute(select(t.agent_snapshot).where(t.agent_snapshot.c.version == version)).first()
        if version
        else None
    )
    installed = http.app.state.agent_bundle
    if version is None and installed is None:
        raise ApiError(503, "context_config_unavailable", "Context configuration is unavailable")
    try:
        loaded = load(snapshot) if version and snapshot else materialize(installed) if not version else None
    except AgentVersionError as error:
        raise ApiError(503, error.code, "Agent snapshot is unavailable") from None
    if loaded is None:
        raise ApiError(503, "snapshot_missing", "Agent snapshot is unavailable")
    if len(set(body.stages)) != len(body.stages) or any(
        stage not in loaded.registry.stages or loaded.registry.stages[stage].kind != "llm"
        for stage in body.stages
    ):
        raise ApiError(422, "invalid_request", "Invalid stages")
    kinds = [condition.kind for condition in body.when]
    if len(set(kinds)) != len(kinds) or ("always" in kinds and len(kinds) != 1):
        raise ApiError(422, "invalid_request", "Invalid conditions")
    values = {condition.kind: condition.values for condition in body.when}
    if any(value not in ("api", "db", "ui") for value in values.get("request_type", ())):
        raise ApiError(422, "invalid_request", "Invalid conditions")
    condition = Condition.model_validate(
        {
            "request_any": values.get("request_type", ()),
            "deps_any": values.get("package", ()),
            "task_files_any": values.get("file", ()),
        }
    )
    target = body.target
    if isinstance(target, AegisflowSkillTarget):
        projects = (
            tuple(
                db.scalars(
                    select(t.project_member.c.project_id)
                    .where(t.project_member.c.actor_id == actor.id)
                    .order_by(t.project_member.c.project_id)
                )
            )
            if target.projects == "all"
            else target.projects
        )
        repository = None
        scope = None if target.projects == "all" else projects
    else:
        projects = tuple(item.projectId for item in target.projects)
        repository = {item.projectId: item.folder for item in target.projects}
        scope = None
    if len(set(projects)) != len(projects):
        raise ApiError(422, "invalid_request", "Invalid projects")
    memberships = set(
        db.scalars(
            select(t.project_member.c.project_id).where(
                t.project_member.c.actor_id == actor.id, t.project_member.c.project_id.in_(projects)
            )
        )
    )
    if memberships != set(projects):
        raise ApiError(422, "invalid_request", "Invalid projects")
    name = _skill_name(candidate["name"])
    reserved = _added_names(loaded)
    names = _skill_names(
        candidate, loaded.config.skills, rename=isinstance(target, AegisflowSkillTarget), reserved=reserved
    )
    same_name = isinstance(target, AegisflowSkillTarget) and any(
        name.casefold() in {item.casefold() for item in reserved} for name in names
    )
    if repository:
        ranked = (
            select(
                t.artifact.c.project_id,
                t.artifact.c.content,
                func.row_number()
                .over(
                    partition_by=t.artifact.c.project_id,
                    order_by=(t.artifact.c.created_at.desc(), t.artifact.c.id.desc()),
                )
                .label("rank"),
            )
            .where(
                t.artifact.c.project_id.in_(projects),
                t.artifact.c.kind == "context_pack",
                t.artifact.c.content.is_not(None),
            )
            .subquery()
        )
        packs = dict(
            db.execute(select(ranked.c.project_id, ranked.c.content).where(ranked.c.rank == 1)).all()
        )
        for project, folder in repository.items():
            pack = packs.get(project)
            tree = pack.get("tree") if isinstance(pack, dict) else None
            paths = tuple(path for path in tree if isinstance(path, str)) if isinstance(tree, list) else ()
            if folder not in _folders(paths):
                raise ApiError(422, "invalid_request", "Invalid folder")
            for skill_name in names:
                prefix = (folder + "/" if folder else "") + ".claude/skills/" + skill_name
                same_name = same_name or any(
                    path == prefix or path.startswith(prefix + "/") for path in paths
                )
    extra = Skill(
        id=name,
        function=name,
        stages=body.stages,
        when={stage: condition for stage in body.stages},
        requires=(),
        source=SkillSource(root="added", path=name),
        sha256="0" * 64,
        summary=(candidate.get("summary") or name)[:160],
        available=True,
        projects=scope,
        repository=repository,
    )
    return preview(
        loaded.config,
        extra,
        body.stages,
        projects
        or ((None,) if isinstance(target, AegisflowSkillTarget) and target.projects == "all" else ()),
        kind=candidate["kind"],
        dangerous=any(f.get("severity") == "danger" for f in candidate.get("findings", ())),
        stale=stale,
        same_name=same_name,
        pull_requests=len(projects) if repository is not None else 0,
        extras=tuple(
            extra.model_copy(
                update={
                    "id": skill_name,
                    "function": skill_name,
                    "source": SkillSource(root="added", path=skill_name),
                }
            )
            for skill_name in names
        ),
    )


class SkillSearchAdd(Contract):
    stages: tuple[str, ...]
    when: tuple[SkillSearchCondition, ...]
    target: AegisflowSkillTarget | RepositorySkillTarget
    asDraft: bool


class SkillSearchAdded(Contract):
    result: Literal["added"]
    skill: str


class SkillSearchDraft(Contract):
    result: Literal["draft"]
    draftId: str


class SkillSearchPullRequest(SkillSearchDelivery):
    pass


class SkillSearchPullRequests(Contract):
    result: Literal["pull_requests"]
    items: tuple[SkillSearchPullRequest, ...]


class SkillSearchProposal(Contract):
    result: Literal["proposal"]


def _add_files(candidate, blobs):
    from pathlib import PurePosixPath

    from aegisflow.context.agent_bundle import AgentVersionError
    from aegisflow.skills_import.archive import read_archive
    from aegisflow.skills_import.unpack import SourceFile, _canonical

    try:
        files = read_archive(blobs, candidate["digest"])
    except (AgentVersionError, KeyError):
        raise ApiError(404, "not_found", "The candidate archive is unavailable") from None
    if candidate["kind"] != "plugin":
        return (candidate["digest"],)
    result = []
    for part in candidate.get("parts", ()):
        if part.get("kind") != "skill" or part.get("used") is not True:
            continue
        roots = [
            str(PurePosixPath(item.path).parent)
            for item in files
            if PurePosixPath(item.path).name == "SKILL.md"
            and PurePosixPath(item.path).parent.name == part["name"]
        ]
        if len(roots) != 1:
            raise ApiError(409, "unsafe_archive", "The candidate archive is not valid")
        prefix = roots[0] + "/"
        subset = tuple(
            SourceFile(path=item.path[len(prefix) :], data=item.data)
            for item in files
            if item.path.startswith(prefix)
        )
        result.append(blobs.write(_canonical(tuple(sorted(subset, key=lambda item: item.path)))))
    if not result:
        raise ApiError(409, "not_found", "The plugin contains no skills")
    return tuple(result)


def _add_event(db, actor, candidate, body, projects, result):
    from aegisflow.events import append_events

    source = candidate.get("source") or {}
    detail = {
        "source": source.get("url"),
        "commit": source.get("commit"),
        "digest": candidate.get("digest"),
        "stages": list(body.stages),
        "scope": body.target.model_dump(mode="json"),
        "result": result,
    }
    db.execute(insert(t.audit_log).values(actor_id=actor.id, action="skill_search.add", detail=detail))
    append_events(db, tuple(projects), "skill_search.add", detail, actor_id=actor.id)


def _complete_add(http: Request, actor: Actor, value: dict) -> dict:
    from dataclasses import replace

    from aegisflow.api.agent_activation import _change
    from aegisflow.api.agent_drafts import RevisionBody, check_in_registry
    from aegisflow.api.budget_policy import _context
    from aegisflow.context.agent_activation import ActivateBody
    from aegisflow.evaluation import pointer

    if value.get("result") != "pending":
        return value
    key = http.headers["idempotency-key"]
    hashed = hashlib.sha256(key.encode()).hexdigest()
    draft_id = value["draftId"]
    with http.app.state.engine.begin() as conn:
        conn.execute(
            text("SELECT pg_advisory_xact_lock(:key)"),
            {"key": lock_key(actor.id, "", "skill-search", key)},
        )
        record = conn.execute(
            select(t.audit_log.c.id, t.audit_log.c.detail).where(
                t.audit_log.c.actor_id == actor.id,
                t.audit_log.c.action == "skill_search.command",
                t.audit_log.c.detail["key"].astext == hashed,
            )
        ).first()
        assert record is not None
        saved = record.detail["value"]
        if saved.get("result") != "pending":
            return saved
        with http.app.state.engine.connect() as read:
            draft = read.execute(select(t.agent_draft).where(t.agent_draft.c.id == draft_id)).first()
        if draft is None:
            if "pullRequests" not in value:
                raise ApiError(404, "not_found", "The draft is unavailable")
            result = {"result": "pull_requests", "items": value["pullRequests"]}
            conn.execute(
                update(t.audit_log)
                .where(t.audit_log.c.id == record.id)
                .values(detail=record.detail | {"value": result})
            )
            return result
        actual = hashlib.sha256(canonical_json(draft.changes)).hexdigest()
        expected_revision = {"open": 1, "checked": 2, "activated": 3}.get(draft.state)
        if (
            actual != value["changesDigest"]
            or draft.author_id != actor.id
            or draft.base_version != value["baseVersion"]
            or draft.revision != expected_revision
        ):
            result = (
                {"result": "pull_requests", "items": value["pullRequests"]}
                if "pullRequests" in value
                else {"result": "draft", "draftId": draft_id}
            )
            conn.execute(
                update(t.audit_log)
                .where(t.audit_log.c.id == record.id)
                .values(detail=record.detail | {"value": result})
            )
            return result
        internal_key = "skill_" + hashlib.sha256((actor.id + key).encode()).hexdigest()
        context = _context(None, http, actor)
        if draft.state == "open":
            try:
                check_in_registry(
                    draft_id,
                    RevisionBody(revision=draft.revision),
                    http,
                    actor,
                    context=replace(
                        context,
                        idempotency_key=internal_key + "_check",
                        if_match=etag_of("agent-draft:" + draft_id, draft.revision),
                    ),
                )
            except ApiError as error:
                if error.status != 503:
                    raise
            with http.app.state.engine.connect() as read:
                draft = read.execute(select(t.agent_draft).where(t.agent_draft.c.id == draft_id)).first()
        if (
            draft is not None
            and draft.state == "checked"
            and draft.revision == 2
            and draft.base_version == value["baseVersion"]
            and hashlib.sha256(canonical_json(draft.changes)).hexdigest() == value["changesDigest"]
        ):
            with http.app.state.engine.connect() as read:
                current = pointer.latest(read)
            try:
                _change(
                    "activate",
                    ActivateBody(
                        digest=draft.checked_digest,
                        reason="Skill added by owner without evaluation",
                        revision=draft.revision,
                        pointerRevision=current.revision if current else 0,
                        confirmUnevaluated=True,
                    ),
                    http,
                    actor,
                    draft_id,
                    context=replace(
                        context,
                        idempotency_key=internal_key + "_activate",
                        if_match=etag_of("agent-draft:" + draft_id, draft.revision),
                    ),
                )
            except ApiError as error:
                if error.status != 503:
                    raise
            with http.app.state.engine.connect() as read:
                draft = read.execute(select(t.agent_draft).where(t.agent_draft.c.id == draft_id)).first()
        result = (
            {"result": "added", "skill": value["skill"]}
            if draft is not None and draft.state == "activated"
            else {"result": "draft", "draftId": draft_id}
        )
        if "pullRequests" in value:
            result = {"result": "pull_requests", "items": value["pullRequests"]}
        conn.execute(
            update(t.audit_log)
            .where(t.audit_log.c.id == record.id)
            .values(detail=record.detail | {"value": result})
        )
        return result


@router.post(
    BASE + "/{search_id}/add",
    response_model=SkillSearchAdded | SkillSearchDraft | SkillSearchPullRequests | SkillSearchProposal,
)
def add_search(search_id: str, body: SkillSearchAdd, http: Request, actor: WriteOwner) -> Response:
    from aegisflow.api.agent_drafts import _installed, create_in_transaction
    from aegisflow.api.blobs import BlobStore, lock_blobs
    from aegisflow.api.commands import Conflict
    from aegisflow.context.agent_bundle import materialize
    from aegisflow.context.agent_changes import AddedSkill, Changes
    from aegisflow.context.agent_versions import effective, load
    from aegisflow.context.config import Condition
    from aegisflow.evaluation import pointer

    def check(db):
        row = (
            db.execute(select(t.skill_search).where(t.skill_search.c.id == search_id).with_for_update())
            .mappings()
            .first()
            if "\x00" not in search_id
            else None
        )
        if row is None:
            raise ApiError(404, "not_found", "Not found")
        match = http.headers.get("if-match")
        if not match:
            raise ApiError(428, "precondition_required", "If-Match is required")
        if match != etag_of(search_id, row["revision"]):
            raise ApiError(409, "stale_revision", "The data has changed")
        if row["state"] != "ready" or row["ticket"] is None:
            raise ApiError(409, "stale_revision", "The ticket is not ready")
        if row["deliveries"] is not None:
            raise ApiError(409, "same_name", "The skill has already been submitted")
        candidate = next(
            (item for item in row["candidates"] if item["id"] == row["ticket"].get("candidateId")), None
        )
        if candidate is None:
            raise ApiError(409, "stale_revision", "The candidate is not available")
        db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": 485901231})
        pointer.lock_latest(db)
        installed = _installed(http)
        version = effective(db, installed)
        loaded = load(db, version) if pointer.active_version(db) else materialize(installed)
        members = tuple(
            db.scalars(
                select(t.project_member.c.project_id)
                .where(t.project_member.c.actor_id == actor.id)
                .order_by(t.project_member.c.project_id)
                .with_for_update(read=True)
            )
        )
        forecast = _preview_search(
            db,
            search_id,
            SkillSearchPreview(stages=body.stages, when=body.when, target=body.target),
            http,
            actor,
        )
        blocked = tuple(
            code
            for code in forecast.blocked
            if not (candidate["kind"] == "mcp" and code == "mcp_not_supported")
        )
        if blocked:
            raise ApiError(409, blocked[0], "The skill cannot be added")
        if isinstance(body.target, RepositorySkillTarget):
            repo_targets = body.target.projects
            projects = tuple(item.projectId for item in repo_targets)
            scope = None
            repository = {item.projectId: item.folder for item in repo_targets}
        else:
            repo_targets = None
            projects = members if body.target.projects == "all" else body.target.projects
            scope = None if body.target.projects == "all" else body.target.projects
            repository = None
        lock_blobs(db, shared=True)
        digests = _add_files(candidate, BlobStore(http.app.state.settings.data_dir))
        if candidate["kind"] == "mcp":
            candidates = [
                item | {"proposal": True} if item["id"] == candidate["id"] else item
                for item in row["candidates"]
            ]
            db.execute(
                update(t.skill_search)
                .where(t.skill_search.c.id == search_id)
                .values(candidates=candidates, revision=t.skill_search.c.revision + 1, updated_at=func.now())
            )
            _add_event(db, actor, candidate, body, projects, "proposal")
            return {"result": "proposal"}
        names = _skill_names(
            candidate, loaded.config.skills, rename=repo_targets is None, reserved=_added_names(loaded)
        )
        if len(names) != len(digests) or not names or len({name.casefold() for name in names}) != len(names):
            raise ApiError(409, "unsafe_archive", "The candidate archive is not valid")
        values = {condition.kind: condition.values for condition in body.when}
        condition = Condition.model_validate(
            {
                "request_any": values.get("request_type", ()),
                "deps_any": values.get("package", ()),
                "task_files_any": values.get("file", ()),
            }
        )
        source = candidate["source"]
        changes = Changes(
            added_skills={
                name: AddedSkill(
                    function=name,
                    summary="Imported skill: " + name,
                    stages=body.stages,
                    when={stage: condition for stage in body.stages},
                    projects=scope,
                    repository=repository,
                    source_url=source["url"],
                    commit=source["commit"],
                    archive_digest=digest,
                )
                for name, digest in zip(names, digests, strict=True)
            }
        )
        stage = body.stages[0] if body.stages else next(iter(loaded.config.prompts))
        created = create_in_transaction(db, http, actor, stage, changes, version)
        if isinstance(created, Conflict):
            raise ApiError(409, created.code, "The draft cannot be created")
        public_items = None
        if repo_targets is not None:
            public_items = [
                {"projectId": item.projectId, "state": "queued", "url": None, "code": None}
                for item in repo_targets
            ]
            deliveries = [
                entry
                | {
                    "folder": item.folder,
                    "names": list(names),
                    "digests": list(digests),
                    "branchName": _skill_name(candidate["name"]),
                    "digest": candidate["digest"],
                }
                for entry, item in zip(public_items, repo_targets, strict=True)
            ]
            db.execute(
                update(t.skill_search)
                .where(t.skill_search.c.id == search_id)
                .values(deliveries=deliveries, revision=t.skill_search.c.revision + 1, updated_at=func.now())
            )
        _add_event(db, actor, candidate, body, projects, "draft")
        if body.asDraft:
            if public_items is not None:
                return {"result": "pull_requests", "items": public_items}
            return {"result": "draft", "draftId": created}
        stored = {"stageId": stage, "data": changes.model_dump(mode="json")}
        return {
            "result": "pending",
            "draftId": created,
            "skill": names[0],
            "baseVersion": version,
            "changesDigest": hashlib.sha256(canonical_json(stored)).hexdigest(),
            **({"pullRequests": public_items} if public_items is not None else {}),
        }

    value = _command(http, actor, "add", {"search": search_id, **body.model_dump(mode="json")}, check)
    return JSONResponse(_complete_add(http, actor, value))
