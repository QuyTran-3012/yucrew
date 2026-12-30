"""Kiểm gói ngoài giao dịch khóa; chốt bằng chứng theo bytes và plan."""

from collections.abc import Callable
from hashlib import sha256
from pathlib import Path

from sqlalchemy import Engine, select

from aegisflow.api.artifacts import PreparedArtifact
from aegisflow.context.agent_bundle import Bundle, content_digest
from aegisflow.context.source_tree import SourceTree
from aegisflow.contracts.artifacts import Plan
from aegisflow.contracts.base import canonical_json, digest_of
from aegisflow.contracts.library import LibraryStack
from aegisflow.db import tables as t
from aegisflow.delivery.git import apply_patch
from aegisflow.execution.adapter import StageInput
from aegisflow.library import loader, packages


def enforced(plan: Plan) -> bool:
    return plan.package_policy is not None or bool(plan.outside_library)


def check_digest(plan: Plan, item: PreparedArtifact) -> str:
    return sha256(
        canonical_json({"plan": digest_of(plan), "artifact": item.ref.model_dump(mode="json")})
    ).hexdigest()


def pinned_stacks(engine: Engine, project: str, request: str) -> tuple[LibraryStack, ...]:
    with engine.connect() as conn:
        row = conn.execute(
            select(t.agent_snapshot)
            .join(t.request, t.request.c.agent_version == t.agent_snapshot.c.version)
            .where(t.request.c.project_id == project, t.request.c.id == request)
        ).first()
        if row is None:
            return ()
        if content_digest(row.content) != row.content_digest:
            raise packages.PackageRejected("library_invalid", ())
        bundle = Bundle.model_validate(row.content)
        if bundle.library_policy is None:
            return ()
        digest = bundle.library_policy.library_digest
        release = conn.execute(select(t.library_release).where(t.library_release.c.digest == digest)).first()
    content = loader.load(release, digest)
    return tuple(stack.metadata for stack in content.stacks)


def tree_check(
    clone: Path, base_sha: str, plan: Plan, stacks: tuple[LibraryStack, ...]
) -> Callable[[str], None] | None:
    if not enforced(plan):
        return None
    base = SourceTree(clone, base_sha)
    before = packages.manifests(base)
    known = packages.known_packages(stacks)
    declared = {(p.ecosystem, packages.normal(p.ecosystem, p.name)) for p in plan.outside_library}

    def check(revision: str) -> None:
        after = packages.result_manifests(base, revision)
        added = packages.undeclared_packages(before, after, known, declared)
        if added:
            raise packages.PackageRejected(
                "package_undeclared", tuple(f"{name} in {path}" for name, path in added)
            )

    return check


def check_outputs(
    engine: Engine,
    store,
    data: StageInput,
    outputs: tuple[PreparedArtifact, ...],
    data_dir: Path,
    *,
    plan: Plan | None = None,
    clone: Path | None = None,
    start_sha: str | None = None,
) -> tuple[PreparedArtifact, ...]:
    from aegisflow.execution.stage_context import find_clone
    from aegisflow.execution.task_source import load_task_source

    if not any(item.ref.kind == "diff" for item in outputs):
        return outputs
    if plan is None:
        artifact = data.artifacts.get("plan")
        if artifact is None:
            return outputs
        plan = Plan.model_validate_json(artifact.content)
    if not enforced(plan):
        return outputs
    if clone is None:
        with engine.connect() as conn:
            clone = find_clone(conn, data.project_id, data.request_id, data_dir)
    if clone is None:
        raise packages.PackageRejected("package_undeclared", ())
    if start_sha is None:
        source = load_task_source(engine, store, clone=clone, stage_input=data) if data.task_key else None
        start_sha = source.start_sha if source else data.base_sha
    check = tree_check(clone, data.base_sha, plan, pinned_stacks(engine, data.project_id, data.request_id))
    assert check is not None
    result = []
    for item in outputs:
        if item.ref.kind == "diff":
            check(apply_patch(clone, start_sha, item.data))
            item = item.model_copy(update={"package_check_digest": check_digest(plan, item)})
        result.append(item)
    return tuple(result)
