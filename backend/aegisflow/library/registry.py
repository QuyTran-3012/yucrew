"""Chuẩn bị Library cho bản nháp Registry và kiểm lại khi kích hoạt."""

from functools import cache

from sqlalchemy import Connection, select, text

from aegisflow.contracts.base import Contract, FrozenMap, Id, Sha256
from aegisflow.contracts.library import LibraryKind, LibraryLimits, LibraryPolicy, LibraryStagePolicy
from aegisflow.db import tables as t
from aegisflow.evaluation.subject import PRODUCT_ROOT
from aegisflow.library import lifecycle, loader
from aegisflow.orchestration.registry import load_registry


class LibraryChange(Contract):
    library_digest: Sha256
    cases_stacks: tuple[Id, ...] = ()
    stages: tuple[LibraryLimits, ...] = ()


class LibraryCandidate(Contract):
    files: FrozenMap[str, str]
    policy: LibraryPolicy
    revision: int


# Không có "designer": mọi rule hiện có là về code, chưa có rule nào cho việc vẽ giao diện.
_ROLE_KINDS: dict[str, tuple[LibraryKind, ...]] = {
    "planner": ("rule", "structure", "check", "test_template", "file_template"),
    "tester": ("rule", "syntax", "test_template"),
    "developer": ("rule", "syntax", "test_template", "file_template"),
    "reviewer": ("rule", "review", "check"),
}


@cache
def default_stages() -> tuple[LibraryStagePolicy, ...]:
    """Stage có model nhận nội dung theo vai; stage kiểm thử máy chỉ nhận check."""
    stages = load_registry(PRODUCT_ROOT).stages
    return tuple(
        LibraryStagePolicy(stage_id=key, kinds=_ROLE_KINDS[stage.role])
        for key, stage in stages.items()
        if stage.role in _ROLE_KINDS and stage.kind == "llm"
    ) + tuple(
        LibraryStagePolicy(stage_id=key, kinds=("check",))
        for key, stage in stages.items()
        if stage.kind == "deterministic" and any(output.name == "verify" for output in stage.outputs)
    )


def default_policy(digest: str) -> LibraryPolicy:
    return LibraryPolicy(library_digest=digest, stages=default_stages())


def policy_for(change: LibraryChange) -> LibraryPolicy:
    """Policy duy nhất ứng với một thay đổi; chủ dự án chỉ chỉnh được giới hạn và stack được bật case."""
    policy = default_policy(change.library_digest)
    limits = {item.stage_id: item for item in change.stages}
    if len(limits) != len(change.stages) or set(limits) - {stage.stage_id for stage in policy.stages}:
        raise lifecycle.LifecycleError("invalid")
    stages = tuple(
        stage.model_copy(update=limits[stage.stage_id].model_dump(exclude={"stage_id"}))
        if stage.stage_id in limits
        else stage
        for stage in policy.stages
    )
    return policy.model_copy(update={"stages": stages, "cases_stacks": change.cases_stacks})


def pilot_passed() -> bool:
    """Bằng chứng phải gắn corpus digest, foundation, model và policy."""
    return False


def _check_revoked(release: lifecycle.Release) -> None:
    ids = tuple(sorted(set(release.rights) | set(release.outdated)))
    if ids:
        raise lifecycle.LifecycleError("library_revoked", ids)


def candidate(conn: Connection, change: LibraryChange) -> LibraryCandidate:
    # Một giao dịch read-only riêng giữ cùng snapshot cho released và nội dung.
    with conn.engine.connect().execution_options(isolation_level="REPEATABLE READ") as snapshot:
        with snapshot.begin():
            snapshot.execute(text("SET TRANSACTION READ ONLY"))
            release = lifecycle.released(snapshot, change.library_digest)
            _check_revoked(release)
            row = snapshot.execute(
                select(t.library_release.c.content).where(t.library_release.c.digest == change.library_digest)
            ).one()
            files = row.content["files"]
    content = loader.parse(files, change.library_digest)
    stacks = {stack.metadata.id for stack in content.stacks}
    if unknown := set(change.cases_stacks) - stacks:
        raise lifecycle.LifecycleError("unknown_stack", tuple(sorted(unknown)))
    if change.cases_stacks and not pilot_passed():
        raise lifecycle.LifecycleError("cases_not_proven", tuple(sorted(change.cases_stacks)))
    return LibraryCandidate(files=files, policy=policy_for(change), revision=release.revision)


def present(conn: Connection, digest: str, revision: int) -> None:
    lifecycle._lock(conn)
    row = conn.execute(
        select(t.library_release.c.revision).where(
            t.library_release.c.digest == digest, t.library_release.c.state == "approved"
        )
    ).first()
    if row is None:
        raise lifecycle.LifecycleError("missing")
    if row.revision != revision:
        raise lifecycle.LifecycleError("stale")
    revoked = lifecycle._revoked(conn, digest)
    ids = tuple(sorted(set(revoked["rights"]) | set(revoked["outdated"])))
    if ids:
        raise lifecycle.LifecycleError("library_revoked", ids)
