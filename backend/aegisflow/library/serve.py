"""Chọn, biên dịch và ghi đúng nội dung thư viện được cấp."""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from sqlalchemy import Engine

from aegisflow.context.compiler import CompileBlocked, PromptPacket
from aegisflow.context.manifests import LibraryManifestOmission, LibraryManifestReference
from aegisflow.context.passages import KnowledgeReference
from aegisflow.contracts.library import LibraryPolicy, LibraryReleaseContent
from aegisflow.library import bindings, use
from aegisflow.library.resolver import Resolution, ResolutionError, resolve
from aegisflow.orchestration.claim import Lease
from aegisflow.orchestration.commit import LeaseLost


@dataclass(frozen=True)
class StageLibrary:
    content: LibraryReleaseContent = field(repr=False)
    policy: LibraryPolicy


def compile_with_library(
    engine: Engine,
    lease: Lease,
    library: StageLibrary,
    stage_id: str,
    paths: tuple[str, ...],
    templates: tuple[str, ...],
    compile: Callable[[Resolution | None], tuple[PromptPacket, tuple[KnowledgeReference, ...]]],
) -> tuple[
    PromptPacket,
    tuple[KnowledgeReference, ...],
    tuple[LibraryManifestReference, ...],
    tuple[LibraryManifestOmission, ...],
]:
    with engine.connect() as conn:
        binding = bindings.pinned(conn, lease.project_id, lease.request_id)
    if binding is None:
        packet, knowledge = compile(None)
        return packet, knowledge, (), ()
    for _ in range(3):
        try:
            with engine.begin() as conn:
                denied = use.withheld(
                    conn, lease.project_id, lease.request_id, lease.attempt_id, library.policy.library_digest
                )
            withheld: dict[str, Literal["rights", "outdated"]] = {id: "rights" for id in denied.rights}
            withheld.update({id: "outdated" for id in denied.outdated})
            resolution = resolve(
                library.content,
                library.policy.library_digest,
                binding,
                library.policy,
                stage_id,
                paths,
                templates,
                withheld=withheld,
            )
            packet, knowledge = compile(resolution)
            with engine.begin() as conn:
                use.give(conn, lease, tuple(item.reference for item in resolution.items))
                denied = use.withheld(
                    conn, lease.project_id, lease.request_id, lease.attempt_id, library.policy.library_digest
                )
        except ResolutionError as error:
            raise CompileBlocked("library_" + error.code, error.ids) from None
        except use.UseError as error:
            if error.code == "lease_lost":
                raise LeaseLost("lease_lost") from None
            if error.code == "library_revoked" and _ < 2:
                continue
            code = error.code if error.code == "library_revoked" else "library_" + error.code
            raise CompileBlocked(code, error.ids) from None
        refs = tuple(
            LibraryManifestReference(
                **item.reference.model_dump(),
                scopes=item.scopes,
                tokens=item.tokens,
                outdated=item.reference.item_id in denied.lagging,
            )
            for item in resolution.items
        )
        omitted = tuple(
            LibraryManifestOmission.model_validate(item.model_dump()) for item in resolution.omitted
        )
        return packet, knowledge, refs, omitted
    raise AssertionError("unreachable")
