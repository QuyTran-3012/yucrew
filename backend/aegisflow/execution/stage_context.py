"""Chuẩn bị ngữ cảnh cho một lượt stage."""

import hashlib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

from sqlalchemy import Connection, Engine, select

from aegisflow.context.compiler import (
    CompileBlocked,
    InputArtifact,
    PromptInputs,
    PromptPacket,
    Repair,
    compile_prompt,
)
from aegisflow.context.config import ContextConfig
from aegisflow.context.manifests import (
    LibraryManifestReference,
    ManifestMetadata,
    ManifestPart,
    ManifestRecord,
    save_manifest,
)
from aegisflow.context.pack import EXTRACTOR_VERSION, build_pack
from aegisflow.context.package_messages import MESSAGES
from aegisflow.context.passages import Passage
from aegisflow.context.projection import mask_secrets
from aegisflow.context.resolver import ResolveBlocked, StageManifest, resolve
from aegisflow.context.skills import repo_skills
from aegisflow.context.slicing import slice_pack
from aegisflow.context.source_tree import SourceRejected, SourceTree
from aegisflow.context.sources import SourceBundle, collect
from aegisflow.contracts.artifacts import (
    Acceptance,
    ArtifactError,
    BrowserQa,
    ContextPack,
    Plan,
    PlanTask,
    parse_artifact,
)
from aegisflow.contracts.base import canonical_json
from aegisflow.db import tables as t
from aegisflow.design.retest import summarize_retest
from aegisflow.execution.adapter import StageInput
from aegisflow.execution.output_facts import request_tags
from aegisflow.execution.review_source import ReviewSource
from aegisflow.execution.task_source import TaskSource
from aegisflow.knowledge.serve import compile_with_knowledge, query_text
from aegisflow.library.serve import StageLibrary, compile_with_library
from aegisflow.orchestration.claim import Lease
from aegisflow.orchestration.outputs import adapter_outputs, file_name
from aegisflow.orchestration.registry import Registry


def lease_of(stage_input: StageInput) -> Lease:
    # Fence đọc hạn lease hiện tại từ cơ sở dữ liệu, không dùng giá trị này.
    return Lease(
        project_id=stage_input.project_id,
        request_id=stage_input.request_id,
        run_id=stage_input.run_id,
        attempt_id=stage_input.attempt_id,
        generation=stage_input.generation,
        policy_epoch=stage_input.policy_epoch,
        expires_at=datetime.min.replace(tzinfo=UTC),
    )


def write_context_pack(clone: Path, base_sha: str, config: ContextConfig, output_dir: Path) -> None:
    pack = build_pack(SourceTree(clone, base_sha), config.digest)
    (output_dir / file_name("context_pack")).write_bytes(canonical_json(pack.model_dump(mode="json")))


class StageBlocked(Exception):
    def __init__(self, reason: str, items: tuple[str, ...] = ()):
        self.reason = reason
        self.items = items
        super().__init__(reason)


def find_clone(conn: Connection, project_id: str, request_id: str, data_dir: Path) -> Path | None:
    row = conn.execute(
        select(t.repository_binding.c.clone_path, t.repository_binding.c.status)
        .select_from(
            t.repository_binding.join(t.request, t.repository_binding.c.project_id == t.request.c.project_id)
        )
        .where(
            t.request.c.project_id == project_id,
            t.request.c.id == request_id,
            t.repository_binding.c.archived_at.is_(None),
        )
    ).first()
    if row is None or not row.clone_path or row.status in ("archived", "disabled"):
        return None
    path = Path(row.clone_path)
    root = data_dir.resolve()
    if not path.is_absolute():
        path = (root / path).resolve()
        if not path.is_relative_to(root):
            return None
    else:
        path = path.resolve()
    if not path.is_dir() or not ((path / ".git" / "objects").is_dir() or (path / "objects").is_dir()):
        return None
    return path


@dataclass(frozen=True)
class StageContext:
    manifest: StageManifest = field(repr=False)
    packet: PromptPacket = field(repr=False)
    pack: ContextPack = field(repr=False)
    tree: SourceTree = field(repr=False)
    task: PlanTask | None = field(repr=False)
    acceptance: Acceptance | None = field(repr=False)
    submit: frozenset[str]
    computed: frozenset[str]
    library: tuple[LibraryManifestReference, ...] = ()


def _compile(
    manifest: StageManifest,
    sources: SourceBundle,
    inputs: PromptInputs,
    window_tokens: int,
    passages: tuple[Passage, ...],
) -> PromptPacket:
    with_passages = inputs.model_copy(update={"knowledge": passages})
    return compile_prompt(manifest, sources, with_passages, window_tokens=window_tokens)


def _writable_lines(files: tuple[str, ...]) -> tuple[str, ...]:
    return (
        ("Files you may change (nothing else is accepted):", *(f"- {path}" for path in files))
        if files
        else ()
    )


def prepare_stage(
    engine: Engine,
    *,
    clone: Path,
    config: ContextConfig,
    registry: Registry,
    stage_input: StageInput,
    certified: frozenset[tuple[str, str]],
    cli: str | None = None,
    window_tokens: int,
    source: TaskSource | None = None,
    review: ReviewSource | None = None,
    knowledge: bool = False,
    library: StageLibrary | None = None,
    writable_files: tuple[str, ...] = (),
    notes: tuple[str, ...] = (),
) -> StageContext:
    stage = registry.stages[stage_input.stage_id]
    computed = adapter_outputs(stage, stage_input.workflow) & frozenset({"diff", "patch"})
    submit = adapter_outputs(stage, stage_input.workflow) - computed
    tree = SourceTree(clone, stage_input.base_sha)
    pack = None
    manifest = None
    packet = None
    references = ()
    library_references = ()
    library_omissions = ()
    task: PlanTask | None = None
    acceptance = None
    error = None
    try:
        artifacts = {
            name: InputArtifact(sha256=value.sha256, content=value.content)
            for name, value in stage_input.artifacts.items()
        }
        if review is not None:
            artifacts.pop("handoff", None)
            artifacts["diff"] = InputArtifact(
                sha256=hashlib.sha256(review.diff).hexdigest(), content=review.diff
            )
        existing = artifacts.get("context_pack")
        if existing is not None:
            try:
                parsed = parse_artifact("context_pack", existing.content)
                if (
                    isinstance(parsed, ContextPack)
                    and (parsed.base_sha, parsed.config_digest, parsed.extractor_version)
                    == (stage_input.base_sha, config.digest, EXTRACTOR_VERSION)
                    and hashlib.sha256(existing.content).hexdigest() == existing.sha256
                ):
                    pack = parsed
            except ArtifactError:
                pass
        if pack is None:
            pack = build_pack(tree, config.digest)
            content = canonical_json(pack.model_dump(mode="json"))
            if existing is not None:
                artifacts["context_pack"] = InputArtifact(
                    sha256=hashlib.sha256(content).hexdigest(), content=content
                )

        def get_artifact(name: str):
            value = artifacts.get(name)
            if value is None:
                return None
            try:
                return parse_artifact(name, value.content)
            except ArtifactError:
                raise CompileBlocked("artifact_invalid", (name,)) from None

        plan = get_artifact("plan")
        acceptance = get_artifact("acceptance")
        task = (
            next((item for item in plan.tasks if item.key == stage_input.task_key), None)
            if isinstance(plan, Plan)
            else None
        )
        sources = collect(tree, task.allowed_files if task else (), stage_input.stage_id)
        manifest = resolve(
            stage_input.stage_id,
            registry,
            config,
            pack,
            sources,
            task,
            request_tags=request_tags(stage_input),
            repo_skills=repo_skills(tree),
            project_id=stage_input.project_id,
            plan_files=tuple(path for item in plan.tasks for path in item.allowed_files)
            if isinstance(plan, Plan)
            else None,
            certified=certified,
            cli=cli or stage_input.cli,
        )
        work_tree = (
            SourceTree(clone, review.head_sha)
            if review
            # Lấy từ điểm bắt đầu, không từ diff cũ của chính task: phần đầu prompt phải giống
            # từng byte giữa các lượt sửa, diff cũ đã nằm ở cuối.
            else (SourceTree(clone, source.start_sha) if source else tree)
        )
        work_pack = (
            build_pack(work_tree, config.digest)
            if review or (source and source.start_sha != stage_input.base_sha)
            else pack
        )
        sliced = (
            slice_pack(
                # File đã xóa chỉ có trong diff; đưa vào đây sẽ thành "file mới".
                work_pack,
                work_tree,
                tuple(p for p in review.changed_files if p in set(work_pack.tree)),
            )
            if review
            else slice_pack(work_pack, work_tree, task.allowed_files)
            if task
            else None
        )
        feedback = stage_input.feedback
        reports = {}
        for name, value in feedback.items():
            if name in ("diff", "patch", "screenshots"):
                continue
            if name == "browser_qa":
                try:
                    qa = parse_artifact(name, value.content)
                    if not isinstance(qa, BrowserQa) or not isinstance(plan, Plan) or task is None:
                        raise ArtifactError("artifact_invalid")
                    reports[name] = summarize_retest(
                        qa, plan, task.key, acceptance if isinstance(acceptance, Acceptance) else None
                    ).encode()
                except ArtifactError:
                    raise CompileBlocked("artifact_invalid", (name,)) from None
            else:
                reports[name] = value.content
        if stage_input.last_error is not None:
            reports["last_error"] = canonical_json(
                {
                    "code": stage_input.last_error.code
                    if mask_secrets(stage_input.last_error.code.encode())
                    == stage_input.last_error.code.encode()
                    else "artifact_invalid",
                    "items": [mask_secrets(item.encode()).decode() for item in stage_input.last_error.items],
                    **(
                        {"message": MESSAGES[stage_input.last_error.code]}
                        if stage_input.last_error.code in MESSAGES
                        else {}
                    ),
                }
            )
        if stage_input.previous_plan is not None:
            reports["previous_plan"] = mask_secrets(stage_input.previous_plan)
        repair = (
            Repair(
                previous_diff=(source.seed if not source.seed_dropped else None)
                if source
                else next(
                    (value.content for name, value in sorted(feedback.items()) if name in ("diff", "patch")),
                    None,
                ),
                reports=reports,
            )
            if feedback or reports or (source and source.seed and not source.seed_dropped)
            else None
        )
        inputs = PromptInputs(
            base_sha=stage_input.base_sha,
            carried_bases=stage_input.carried_bases,
            workflow=stage_input.workflow,
            request_key=stage_input.request_key,
            title=stage_input.title,
            description=stage_input.description,
            stage_prompt=config.prompts[stage_input.stage_id]
            + "".join(f"{line}\n" for line in (*_writable_lines(writable_files), *notes)),
            outputs=tuple(sorted(submit)),
            artifacts=artifacts,
            pack=pack,
            slice=sliced,
            task=task,
            dependency_handoffs=review.handoffs if review else (source.handoffs if source else {}),
            task_keys=tuple(review.handoffs) if review else (),
            criteria=review.criteria if review else None,
            repair=repair,
            owner_feedback=stage_input.owner_feedback,
            manager_note=stage_input.manager_note,
            declared_inputs=stage.inputs,
            optional_inputs=stage.optional_inputs,
        )
        limits = config.knowledge.get(stage_input.stage_id) if knowledge else None

        def compile_packet(selected):
            selected_inputs = (
                inputs.model_copy(update={"library": selected}) if selected is not None else inputs
            )
            if limits is None:
                return compile_prompt(manifest, sources, selected_inputs, window_tokens=window_tokens), ()
            return compile_with_knowledge(
                engine,
                lease_of(stage_input),
                stack=pack.stack,
                text=query_text(stage_input.title, stage_input.description, task),
                max_tokens=limits.max_tokens,
                compile=partial(_compile, manifest, sources, selected_inputs, window_tokens),
            )

        if library is None:
            packet, references = compile_packet(None)
        else:
            paths = review.changed_files if review else task.allowed_files if task else ()
            packet, references, library_references, library_omissions = compile_with_library(
                engine,
                lease_of(stage_input),
                library,
                stage_input.stage_id,
                paths,
                task.file_templates if task else (),
                compile_packet,
            )
    except (ResolveBlocked, CompileBlocked, SourceRejected) as exc:
        error = exc
    items = (
        ((error.path,) if isinstance(error, SourceRejected) and error.path else ())
        if isinstance(error, SourceRejected)
        else (error.items if error else ())
    )
    digest = (
        manifest.digest
        if manifest
        else hashlib.sha256(
            canonical_json(
                {
                    "stage_id": stage_input.stage_id,
                    "reason": error.code if error else None,
                    "items": list(items),
                }
            )
        ).hexdigest()
    )
    metadata = (
        ManifestMetadata.from_stage(manifest)
        if manifest
        else ManifestMetadata(stage_id=stage_input.stage_id, digest=digest)
    )
    metadata = metadata.model_copy(
        update={
            "blocked_items": items,
            "knowledge": references,
            "library": library_references,
            "library_omitted": library_omissions,
        }
    )
    record = ManifestRecord(
        stage_id=stage_input.stage_id,
        policy_epoch=stage_input.policy_epoch,
        status="blocked" if error else "compiled",
        reason=error.code if error else None,
        base_sha=stage_input.base_sha,
        config_digest=config.digest,
        manifest_digest=digest,
        pack_sha256=hashlib.sha256(canonical_json(pack.model_dump(mode="json")) if pack else b"").hexdigest(),
        prompt_digest=packet.digest if packet else None,
        estimated_tokens=packet.estimated_tokens if packet else 0,
        window_tokens=window_tokens,
        manifest=metadata,
        parts=tuple(ManifestPart.model_validate(part.model_dump()) for part in packet.parts)
        if packet
        else (),
        dropped=packet.dropped if packet else (),
    )
    with engine.begin() as conn:
        save_manifest(conn, lease_of(stage_input), record)
    if error:
        raise StageBlocked(error.code, items) from None
    assert manifest is not None and packet is not None and pack is not None
    return StageContext(
        manifest,
        packet,
        pack,
        tree,
        task,
        acceptance if isinstance(acceptance, Acceptance) else None,
        submit,
        computed,
        library_references,
    )
